from datetime import datetime, timedelta, timezone

from jp_deal_finder.models import JunkTier, Listing
from jp_deal_finder.scoring import (
    classify_junk,
    compute_comp_stats,
    detect_decoy,
    extract_flaw_signals,
    parse_shutter_count,
    score_listings,
    strip_boilerplate,
)


def _listing(
    item_id: str,
    name: str,
    price: int,
    *,
    status: str = "ITEM_STATUS_ON_SALE",
    created: datetime | None = None,
    description: str | None = None,
) -> Listing:
    return Listing(
        id=item_id,
        name=name,
        price=price,
        status=status,
        thumbnails=("https://example.com/img.jpg",),
        created=created,
        updated=created,
        description=description,
    )


def test_detect_decoy_catches_boxes_manuals_and_accessories():
    assert detect_decoy("ゲームボーイポケット 空箱")[0] is True
    assert detect_decoy("ニンテンドー3DS 説明書のみ")[0] is True
    assert detect_decoy("オリンパス XA ケースのみ")[0] is True
    assert detect_decoy("ゲームボーイアドバンスSP 互換バッテリー")[0] is True


def test_detect_decoy_allows_main_unit_with_charger_set():
    is_decoy, reasons = detect_decoy("ゲームボーイアドバンスSP 本体 充電器セット")
    assert is_decoy is False
    assert reasons == ()


def test_detect_decoy_explicit_only_overrides_body_word():
    is_decoy, reasons = detect_decoy("ゲームボーイ 本体 箱のみ")
    assert is_decoy is True
    assert "箱のみ" in reasons


def test_detect_decoy_description_checks_respect_hardware_guard():
    is_decoy, reasons = detect_decoy("ゲームボーイ", description="空箱での発送となります")
    assert is_decoy is True
    assert "空箱" in reasons

    is_decoy_guarded, reasons_guarded = detect_decoy(
        "ゲームボーイ 本体", description="空箱もお付けします"
    )
    assert is_decoy_guarded is False
    assert reasons_guarded == ()


def test_classify_junk_tiers_and_precedence():
    tier, signals = classify_junk("オリンパス XA 動作未確認 電池なし")
    assert tier is JunkTier.PROMISING_JUNK
    assert "動作未確認" in signals

    tier_bare, signals_bare = classify_junk("ゲームボーイポケット ジャンク")
    assert tier_bare is JunkTier.PROMISING_JUNK
    assert "ジャンク" in signals_bare

    tier_hard, signals_hard = classify_junk("動作未確認 液晶割れ ジャンク")
    assert tier_hard is JunkTier.HARD_JUNK
    assert "液晶割れ" in signals_hard

    tier_desc, signals_desc = classify_junk("ゲームボーイ本体", description="水没して起動不可です")
    assert tier_desc is JunkTier.HARD_JUNK
    assert "水没" in signals_desc

    tier_normal, signals_normal = classify_junk("オリンパス XA 動作確認済み 美品")
    assert tier_normal is JunkTier.NORMAL
    assert signals_normal == ()


def test_compute_comp_stats_excludes_decoys_and_iqr_outliers():
    sold = [
        _listing("s1", "ゲームボーイポケット 本体", 5000, status="ITEM_STATUS_SOLD_OUT"),
        _listing("s2", "ゲームボーイポケット 本体", 5500, status="ITEM_STATUS_SOLD_OUT"),
        _listing("s3", "ゲームボーイポケット 本体", 6000, status="ITEM_STATUS_SOLD_OUT"),
        _listing("s4", "ゲームボーイポケット 本体", 6000, status="ITEM_STATUS_SOLD_OUT"),
        _listing("s5", "ゲームボーイポケット 本体", 6500, status="ITEM_STATUS_SOLD_OUT"),
        _listing("s6", "ゲームボーイポケット 本体", 7000, status="ITEM_STATUS_SOLD_OUT"),
        _listing("s7", "ゲームボーイポケット 本体", 7500, status="ITEM_STATUS_SOLD_OUT"),
        _listing("s8", "ゲームボーイポケット 新品未開封", 50000, status="ITEM_STATUS_SOLD_OUT"),  # IQR outlier
        _listing("s9", "ゲームボーイポケット 空箱", 1200, status="ITEM_STATUS_SOLD_OUT"),  # Decoy
        _listing("s10", "ゲームボーイポケット 説明書のみ", 800, status="ITEM_STATUS_SOLD_OUT"),  # Decoy
    ]
    stats = compute_comp_stats("ゲームボーイポケット", sold)
    assert stats.raw_count == 10
    assert stats.excluded_decoys == 2
    assert stats.clean_count == 7  # 50000 outlier trimmed
    assert stats.median_price == 6000.0
    assert stats.low_confidence is False


def test_compute_comp_stats_marks_low_confidence_below_5_clean_comps():
    sold = [
        _listing("s1", "Rare Camera", 10000, status="ITEM_STATUS_SOLD_OUT"),
        _listing("s2", "Rare Camera", 12000, status="ITEM_STATUS_SOLD_OUT"),
        _listing("s3", "Rare Camera", 14000, status="ITEM_STATUS_SOLD_OUT"),
    ]
    stats = compute_comp_stats("Rare Camera", sold)
    assert stats.clean_count == 3
    assert stats.median_price == 12000.0
    assert stats.low_confidence is True


def test_compute_comp_stats_handles_no_clean_comps():
    sold = [
        _listing("s1", "ゲームボーイポケット 空箱", 1200, status="ITEM_STATUS_SOLD_OUT"),
        _listing("s2", "ゲームボーイポケット 説明書のみ", 800, status="ITEM_STATUS_SOLD_OUT"),
    ]
    stats = compute_comp_stats("ゲームボーイポケット", sold)
    assert stats.raw_count == 2
    assert stats.excluded_decoys == 2
    assert stats.clean_count == 0
    assert stats.median_price is None
    assert stats.q1_price is None
    assert stats.q3_price is None
    assert stats.min_price is None
    assert stats.max_price is None
    assert stats.low_confidence is True


def test_score_listings_ranks_underpriced_and_promising_junk_above_hard_junk():
    now = datetime(2026, 12, 20, 8, 0, tzinfo=timezone.utc)
    sold = [
        _listing(f"s{i}", "オリンパス XA", 10000, status="ITEM_STATUS_SOLD_OUT")
        for i in range(6)
    ]
    stats = compute_comp_stats("オリンパス XA", sold)

    active = [
        _listing("a_overpriced", "オリンパス XA 美品", 12000, created=now - timedelta(days=5)),
        _listing("a_hard_junk", "オリンパス XA 液晶割れ 部品取り", 4000, created=now - timedelta(days=2)),
        _listing("a_promising", "オリンパス XA 動作未確認 電池なし", 5000, created=now - timedelta(hours=3)),
        _listing("a_normal_deal", "オリンパス XA 本体", 6000, created=now - timedelta(days=3)),
    ]

    scored = score_listings(active, stats, junk_mode=True, source_query="オリンパス XA", now=now)
    ids = [s.listing.id for s in scored]
    assert ids[0] == "a_promising"
    assert ids.index("a_normal_deal") < ids.index("a_overpriced")
    assert scored[0].discount_pct == 50.0
    # Base 50 + 12 promising junk + 5 fresh (<24h) = 67.0
    assert scored[0].deal_score == 67.0


def test_score_listings_non_junk_mode_low_confidence_and_decoy_penalty():
    now = datetime(2026, 12, 20, 8, 0, tzinfo=timezone.utc)
    sold_confident = [
        _listing(f"s{i}", "オリンパス XA", 10000, status="ITEM_STATUS_SOLD_OUT")
        for i in range(5)
    ]
    stats_confident = compute_comp_stats("オリンパス XA", sold_confident)

    active = [
        _listing("a_promising_deep", "オリンパス XA 動作未確認", 7000, created=now - timedelta(days=3)),
        _listing("a_promising_shallow", "オリンパス XA 動作未確認", 8000, created=now - timedelta(days=3)),
        _listing("a_hard", "オリンパス XA 液晶割れ", 5000, created=now - timedelta(days=3)),
        _listing("a_decoy", "オリンパス XA 空箱", 2000, created=now - timedelta(days=3)),
    ]
    scored = score_listings(active, stats_confident, junk_mode=False, now=now)
    by_id = {s.listing.id: s for s in scored}

    assert by_id["a_promising_deep"].deal_score == 35.0  # 30.0 + 5.0 (>=25% discount)
    assert by_id["a_promising_shallow"].deal_score == 20.0  # 20.0 + 0.0 (<25% discount)
    assert by_id["a_hard"].deal_score == 20.0  # 50.0 - 30.0
    assert by_id["a_decoy"].deal_score == -20.0  # 80.0 - 100.0
    assert by_id["a_decoy"].source_query == "オリンパス XA"

    low_conf_stats = compute_comp_stats("オリンパス XA", sold_confident[:3])
    scored_low = score_listings(
        [_listing("a_only", "オリンパス XA 本体", 5000, created=now - timedelta(days=3))],
        low_conf_stats,
        now=now,
    )
    assert scored_low[0].discount_pct == 50.0
    assert scored_low[0].deal_score == 0.0


def test_score_listings_guards_zero_price_under_confident_and_low_confidence_stats():
    naive_now = datetime(2026, 12, 20, 8, 0)  # Also exercises naive `now` normalization
    sold_confident = [
        _listing(f"s{i}", "オリンパス XA", 10000, status="ITEM_STATUS_SOLD_OUT")
        for i in range(6)
    ]
    stats_confident = compute_comp_stats("オリンパス XA", sold_confident)

    active = [
        _listing("a_no_price", "オリンパス XA 動作未確認", 0, created=datetime(2026, 12, 20, 7, 0, tzinfo=timezone.utc)),
        _listing("a_normal", "オリンパス XA 本体", 9000, created=datetime(2026, 12, 10, 7, 0, tzinfo=timezone.utc)),
        _listing("a_overpriced_hard", "オリンパス XA 液晶割れ", 25000, created=datetime(2026, 12, 10, 7, 0, tzinfo=timezone.utc)),
    ]
    scored_conf = score_listings(active, stats_confident, junk_mode=True, now=naive_now)
    by_id_conf = {s.listing.id: s for s in scored_conf}
    assert by_id_conf["a_no_price"].discount_pct is None
    assert scored_conf[-1].listing.id == "a_no_price"
    assert [s.listing.id for s in scored_conf].index("a_normal") < [s.listing.id for s in scored_conf].index("a_no_price")

    low_conf_stats = compute_comp_stats("オリンパス XA", sold_confident[:2])
    scored_low = score_listings(active, low_conf_stats, junk_mode=True, now=naive_now)
    by_id_low = {s.listing.id: s for s in scored_low}
    assert by_id_low["a_no_price"].discount_pct is None
    assert scored_low[-1].listing.id == "a_no_price"
    assert [s.listing.id for s in scored_low].index("a_normal") < [s.listing.id for s in scored_low].index("a_no_price")


def test_strip_boilerplate_and_classify_junk_avoids_warranty_false_positives():
    shop_desc = (
        "■動作状況\n"
        "通電、シャッター、AF機能します。\n"
        "液晶表示問題ありません。\n"
        "注意事項\n"
        "■以下の事項は保証対象外となります。\n"
        "・落下、水没、誤った使用など、落札者様の不備による不具合\n"
        "・ジャンク品\n"
    )
    cleaned = strip_boilerplate(shop_desc)
    assert "水没" not in cleaned
    assert "ジャンク" not in cleaned
    assert "シャッター" in cleaned
    assert classify_junk("OLYMPUS OM-D E-M1 Mark III", shop_desc) == (JunkTier.NORMAL, ())

    return_policy_desc = (
        "【光学コンディション】\n"
        "[ クモリ ] - 無し\n"
        "[ カビ ] - 無し\n"
        "◇◆返品サービス◆◇\n"
        "※キズをつけられたり、破損などの場合は対象外とさせて頂きます。\n"
        "◇◆初期不良対応◆◇\n"
        "(ジャンク品を除く)返金対応させて頂きます。\n"
    )
    assert classify_junk("M.Zuiko 12-50mm", return_policy_desc) == (JunkTier.NORMAL, ())

    inline_exclusion = "外観良好です。落下、水没、衝撃による故障は保証対象外です。動作正常。"
    assert classify_junk("LUMIX 14-42mm", inline_exclusion) == (JunkTier.NORMAL, ())


def test_classify_junk_still_catches_real_defects_outside_boilerplate():
    tier_flood, sig_flood = classify_junk("OLYMPUS", "水没後、修理に出して返却されたものです。")
    assert tier_flood is JunkTier.HARD_JUNK
    assert "水没" in sig_flood

    tier_drop, sig_drop = classify_junk("LUMIX", "落下して破損しました。注意事項\n保証対象外")
    assert tier_drop is JunkTier.HARD_JUNK
    assert "破損" in sig_drop


def test_classify_junk_ignores_negated_hard_junk_checklists():
    desc = "画面：スレ・キズ・コーティング剥離・焼け・変色・ドット抜け・液漏れなし\n動作確認済み"
    assert classify_junk("LUMIX DMC-GF5", desc) == (JunkTier.NORMAL, ())

    desc_damage = "経年によるスレがありますが、大きな破損は見られません。\n動作正常です。"
    assert classify_junk("FinePix S200EXR", desc_damage) == (JunkTier.NORMAL, ())

    desc_mixed = "画面に液漏れなし。\nただし本体底面に破損あり。"
    tier, signals = classify_junk("Camera", desc_mixed)
    assert tier is JunkTier.HARD_JUNK
    assert "破損" in signals
    assert "液漏れ" not in signals

    desc_next_sentence = "画面に液漏れ。\n問題はなし。"
    tier_next, signals_next = classify_junk("Camera", desc_next_sentence)
    assert tier_next is JunkTier.HARD_JUNK
    assert "液漏れ" in signals_next

    tier_power, sig_power = classify_junk("カメラ", "電源が入らないため出品します。")
    assert tier_power is JunkTier.HARD_JUNK
    assert "電源が入らない" in sig_power

    tier_lens_err, sig_lens_err = classify_junk("E-M5", "液晶にレンズを確認してくださいと表示されます。")
    assert tier_lens_err is JunkTier.HARD_JUNK
    assert "レンズを確認してください" in sig_lens_err

    tier_after_inline, sig_after_inline = classify_junk(
        "カメラ",
        "落下、水没による故障は保証対象外。\nレンズの状態を確認してくださいと表示されます。",
    )
    assert tier_after_inline is JunkTier.HARD_JUNK
    assert "レンズの状態を確認してください" in sig_after_inline


def test_classify_junk_power_on_checked_full_vs_power_on_only():
    full_tested_desc = (
        "◆動作\n"
        "機能系良好です。\n"
        "通電確認済み、シャッター切れて、\n"
        "テスト用レンズ取り付けて、ピント合焦時のAFフォーカスロック\n"
        "コントロールボタン、ダイヤル、タッチパネル操作、記録再生等\n"
        "スムーズに動作致します！\n"
    )
    assert classify_junk("★極上品★LUMIX DC-GX7MK3-K", full_tested_desc) == (JunkTier.NORMAL, ())

    tier_only, sig_only = classify_junk("カメラ", "通電確認のみ行いました。")
    assert tier_only is JunkTier.PROMISING_JUNK
    assert "通電のみ" in sig_only or "通電確認" in sig_only

    tier_bare, sig_bare = classify_junk("カメラ", "通電確認済みです。")
    assert tier_bare is JunkTier.PROMISING_JUNK
    assert "通電確認" in sig_bare

    tier_mixed, sig_mixed = classify_junk("カメラ", "通電確認済み。シャッター・AFなどその他動作未確認です。")
    assert tier_mixed is JunkTier.PROMISING_JUNK
    assert "動作未確認" in sig_mixed


def test_parse_shutter_count_patterns_and_guards():
    assert parse_shutter_count("OM-D E-M5", "シャッター回数は30772回です。") == 30772
    assert parse_shutter_count("E-M1 Mark II", "《ショット数11,052回》") == 11052
    assert parse_shutter_count("GX7", "ショット数わずか229回！美品") == 229
    assert parse_shutter_count("E-M10", "S数 9525枚") == 9525
    assert parse_shutter_count("E-M5 Mark II", "シャッター数：約2013回") == 2013
    assert parse_shutter_count("OM-1 【6,930回】") == 6930
    assert parse_shutter_count("E-M1", "ショット数 102,164") == 102164
    assert parse_shutter_count("E-M1", "ショット数：３，０３５回") == 3035

    # False-positive guards
    assert parse_shutter_count("E-M1 Mark III", "耐久ショット数は20万回です。") is None
    assert parse_shutter_count("E-M1", "シャッター耐久 150,000回") is None
    assert parse_shutter_count("レンズ 35mm", "送料2000円、解像度1280x720") is None
    assert parse_shutter_count("カメラ", "シャッタースピード 1/4000") is None


def test_extract_flaw_signals_and_optical_negation():
    flaws_tripod = extract_flaw_signals(
        "OLYMPUS OM-D E-M5 Markiii",
        "購入時から三脚ネジ穴の部分が破損していたため、エポキシパテで補修しています。",
    )
    assert "三脚ネジ穴破損/補修" in flaws_tripod
    assert "エポキシパテ補修" in flaws_tripod

    flaws_ring = extract_flaw_signals(
        "LUMIX 12-32mm",
        "持病であるズームリング外れが頻発するため値下げ。カビ等は見受けられず、曇りも少ないと思います。",
    )
    assert "ズームリング異常" in flaws_ring
    assert "カビ" not in flaws_ring
    assert "曇り" in flaws_ring

    flaws_misc = extract_flaw_signals(
        "難あり レンズ",
        "フィルター枠歪みあり。外装リング欠損。ファインダーにコーティング劣化。ギーコガーコ音。",
    )
    for expected in ("難あり", "フィルター枠歪み", "外装リング欠損", "コーティング劣化", "異音(ギーコガーコ)"):
        assert expected in flaws_misc

    flaws_haze = extract_flaw_signals(
        "LUMIX 12-32mm",
        "◆光学: 後玉に小クモリがあります。\n注意事項\n・微細なゴミやカビ、くもり",
    )
    assert "小クモリ" in flaws_haze
    assert "カビ" not in flaws_haze

    flaws_err = extract_flaw_signals("E-M5", "レンズを確認してください。未確認項目あり。")
    assert "レンズ確認エラー" in flaws_err
    assert "未確認" in flaws_err

    # Negated optical statements must NOT trigger warnings
    assert extract_flaw_signals("レンズ", "カビ・クモリなし。カビ・くもりはありません。") == ()
    assert extract_flaw_signals("レンズ", "[  クモリ  ] - 無し\n[   カビ   ] - 無し") == ()
    assert extract_flaw_signals("レンズ", "カビやクモリは見当たりません。") == ()
    assert extract_flaw_signals("レンズ", "センサー内、キズ、カビ見られません。") == ()

    # Mixed positive & negative on the same line
    mixed1 = extract_flaw_signals("レンズ", "カビなし・小クモリあり")
    assert "カビ" not in mixed1
    assert "小クモリ" in mixed1

    mixed2 = extract_flaw_signals("レンズ", "カビあり・クモリなし")
    assert "カビ" in mixed2
    assert "クモリ" not in mixed2


def test_detect_decoy_expanded_camera_accessories_and_attachment_guards():
    assert detect_decoy("OLYMPUS レンズフード LH-55B")[0] is True
    assert detect_decoy("OLYMPUS フードのみ")[0] is True
    assert detect_decoy("OLYMPUS 光学ビューファインダー VF-1")[0] is True
    assert detect_decoy("ワイドコンバージョンレンズ WCON-P01")[0] is True
    assert detect_decoy("コンバージョンレンズ 0.8x")[0] is True
    assert detect_decoy("フィッシュアイコンバーター FCON-P01")[0] is True
    assert detect_decoy("OLYMPUS 自動開閉式レンズキャップ LC-37C")[0] is True
    assert detect_decoy("M.ZUIKO 自動開閉キャップ")[0] is True
    assert detect_decoy("レンズ キャップのみ")[0] is True
    assert detect_decoy("保護 フィルターのみ")[0] is True
    assert detect_decoy("マウントアダプターのみ")[0] is True
    assert detect_decoy("トヨタ GX71 マークII ミニカー")[0] is True

    # Real lenses/cameras with attached accessories must NOT be flagged as decoys
    assert detect_decoy("OLYMPUS M.ZUIKO 12-40mm F2.8 PRO レンズフード付")[0] is False
    assert detect_decoy("OLYMPUS M.ZUIKO 14-42mm EZ 自動開閉キャップ付")[0] is False
    assert detect_decoy("LUMIX 12-32mm 純正フード付 フィルター付 キャップ付")[0] is False
    assert detect_decoy("M.ZUIKO 25mm F1.8 純正フード付属")[0] is False


def test_score_listings_adjusts_for_shutter_count_and_flaw_warnings():
    now = datetime(2026, 12, 20, 8, 0, tzinfo=timezone.utc)
    sold = [_listing(f"s{i}", "OM-D E-M1", 50000, status="ITEM_STATUS_SOLD_OUT") for i in range(6)]
    stats = compute_comp_stats("OM-D E-M1", sold)

    active = [
        _listing("low_s", "OM-D E-M1", 40000, description="ショット数 3,000回", created=now - timedelta(days=5)),
        _listing("mid_s", "OM-D E-M1", 40000, description="ショット数 12,000回", created=now - timedelta(days=5)),
        _listing("neutral_s", "OM-D E-M1", 40000, description="ショット数 30,000回", created=now - timedelta(days=5)),
        _listing("high_s", "OM-D E-M1", 40000, description="ショット数 60,000回", created=now - timedelta(days=5)),
        _listing("vhigh_s", "OM-D E-M1", 40000, description="ショット数 120,000回", created=now - timedelta(days=5)),
        _listing("flawed", "OM-D E-M1", 40000, description="コーティング劣化あり", created=now - timedelta(days=5)),
    ]
    scored = score_listings(active, stats, now=now)
    by_id = {s.listing.id: s for s in scored}

    assert by_id["low_s"].shutter_count == 3000
    assert by_id["low_s"].deal_score == 24.0  # 20 + 4
    assert by_id["mid_s"].deal_score == 22.0  # 20 + 2
    assert by_id["neutral_s"].deal_score == 20.0  # 20 + 0
    assert by_id["high_s"].deal_score == 12.0  # 20 - 8
    assert by_id["vhigh_s"].deal_score == 5.0  # 20 - 15
    assert by_id["flawed"].flaw_warnings == ("コーティング劣化",)
    assert by_id["flawed"].deal_score == 15.0  # 20 - 5
    assert [s.listing.id for s in scored][0] == "low_s"
