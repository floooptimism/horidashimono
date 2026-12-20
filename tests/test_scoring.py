from datetime import datetime, timedelta, timezone

from jp_deal_finder.models import JunkTier, Listing
from jp_deal_finder.scoring import (
    classify_junk,
    compute_comp_stats,
    detect_decoy,
    score_listings,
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
