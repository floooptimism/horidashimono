from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from statistics import median

from jp_deal_finder.links import build_links
from jp_deal_finder.models import CompStats, JunkTier, Listing, ScoredListing

STRICT_DECOY_TERMS: tuple[str, ...] = (
    "空箱",
    "箱のみ",
    "外箱のみ",
    "化粧箱のみ",
    "説明書のみ",
    "取説のみ",
    "マニュアルのみ",
    "カタログ",
    "ケーブルのみ",
    "充電器のみ",
    "アダプターのみ",
    "リモコンのみ",
    "ケースのみ",
    "ポーチのみ",
    "ストラップのみ",
    "蓋のみ",
    "フタのみ",
    "電池蓋",
    "カバーのみ",
    "保護フィルム",
    "液晶フィルム",
    "フードのみ",
    "キャップのみ",
    "フィルターのみ",
    "マウントアダプターのみ",
    "ミニカー",
    "レンズフード",
    "光学ビューファインダー",
    "ワイドコンバージョンレンズ",
    "コンバージョンレンズ",
    "フィッシュアイコンバーター",
    "自動開閉式レンズキャップ",
    "自動開閉キャップ",
)

# Accessory terms that should NOT mark a real lens/camera as a decoy when clearly
# listed as included/attached (e.g. "12-40mm F2.8 レンズフード付").
ATTACHMENT_GUARDED_DECOY_TERMS: frozenset[str] = frozenset(
    {
        "レンズフード",
        "光学ビューファインダー",
        "ワイドコンバージョンレンズ",
        "コンバージョンレンズ",
        "フィッシュアイコンバーター",
        "自動開閉式レンズキャップ",
        "自動開閉キャップ",
    }
)

SOFT_DECOY_TERMS: tuple[str, ...] = (
    "互換",
    "交換用",
    "保護ケース",
    "収納ケース",
)

HARDWARE_GUARD_TERMS: tuple[str, ...] = (
    "本体",
    "セット",
    "カメラ",
)

HARD_JUNK_TERMS: tuple[str, ...] = (
    "液晶割れ",
    "画面割れ",
    "液漏れ",
    "水没",
    "部品取り",
    "パーツ取り",
    "起動不可",
    "電源入らず",
    "電源が入らない",
    "電源が入りません",
    "電源はいらない",
    "通電不可",
    "不動",
    "破損",
    "割れて",
    "ジャンク完全",
    "カビ多数",
    "バルサム切れ",
    "シャッター切れず",
    "レンズの状態を確認してください",
    "レンズを確認してください",
)

PROMISING_JUNK_TERMS: tuple[str, ...] = (
    "動作未確認",
    "通電確認",
    "通電OK",
    "通電のみ",
    "充電器なし",
    "充電器欠品",
    "バッテリーなし",
    "電池なし",
    "現状品",
    "未チェック",
    "動作チェックなし",
    "ジャンク",
)

_UNTESTED_LANGUAGE_TERMS: tuple[str, ...] = (
    "未確認",
    "未チェック",
    "動作チェックなし",
    "通電のみ",
    "それ以上",
    "までは確認",
    "詳細な動作",
    "その他は未",
    "その他の動作は未",
)

_FUNCTIONAL_CHECK_TERMS: tuple[str, ...] = (
    "シャッター",
    "AF",
    "フォーカス",
    "フラッシュ",
    "液晶",
    "記録",
    "再生",
    "ズーム",
    "メニュー",
    "ダイヤル",
    "動作良好",
    "問題なく",
    "問題ありません",
    "問題ございません",
    "スムーズに動作",
    "正常に動作",
    "機能系良好",
    "動作確認済",
    "動作確認済み",
)

_POLICY_SECTION_HEADER_RE = re.compile(
    r"^\s*[■□◆◇★☆※●○▼▽【\[\s]*"
    r"(?:"
    r"注意事項"
    r"|当店の保証について"
    r"|返品[・/]?保証について"
    r"|返品対応サービス"
    r"|返品サービス"
    r"|初期不良対応"
    r"|保証について"
    r")",
)

_EXCLUSION_LIST_INTRO_RE = re.compile(
    r"(?:"
    r"以下(?:のもの|の事項|の点|のケース)?は保証(?:の)?対象外"
    r"|保証(?:の)?対象外(?:となります|ですので|です)"
    r"|^\s*[※■◆●・]*\s*保証(?:の)?対象外[：:。\s]*$"
    r")"
)

_BULLET_LINE_RE = re.compile(r"^\s*[・•※\-●○*■□◆◇★☆]")

_INLINE_BOILERPLATE_CLAUSE_RE = re.compile(
    r"(?:"
    r"保証(?:の)?対象外"
    r"|対象外とさせ"
    r"|返品.{0,8}対象外"
    r"|保証.{0,6}(?:いたしません|できません|出来ません|しかねます)"
    r"|ジャンク品?(?:を|は)?除[くき]"
    r")"
)

_FULLWIDTH_TRANS = str.maketrans("０１２３４５６７８９，", "0123456789,")

_SHUTTER_LABELED_RE = re.compile(
    r"(?P<label>ショット数|シャッター回数|シャッター数|Ｓ数|S数|シャッター|ショット)"
    r"(?P<sep>[^\n\d]{0,14}?)"
    r"(?P<num>\d{1,3}(?:,\d{3})+|\d+)"
    r"(?P<unit>\s*(?:回|枚))?"
    r"(?P<tail>[^\n]{0,6})"
)

_SHUTTER_BRACKETED_RE = re.compile(
    r"[【《「『]\s*約?\s*(?P<num>\d{1,3}(?:,\d{3})+|\d+)\s*(?:回|枚)\s*[】》」』]"
)

_BAD_SHUTTER_TAIL_RE = re.compile(
    r"^\s*(?:万|億|千|円|mm|cm|m\b|g\b|kg|Hz|fps|px|画素|bit|倍|V\b|W\b|mAh|%|秒|分|時間|年|月|日|x|×|/)"
)

_FLAW_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("三脚ネジ穴破損/補修", re.compile(r"三脚ネジ穴.{0,12}(?:破損|割れ|ヒビ|欠け|パテ|補修|グラつき)")),
    ("エポキシパテ補修", re.compile(r"エポキシパテ")),
    ("ズームリング異常", re.compile(r"ズームリング.{0,12}(?:外れ|凹み|へこみ|歪|ガタ|緩)")),
    ("フィルター枠歪み", re.compile(r"フィルター枠.{0,12}(?:歪|凹み|へこみ|割れ|欠け|破損)")),
    ("外装リング欠損", re.compile(r"外装リング.{0,10}(?:欠損|欠品|外れ|なし|無し)")),
    ("コーティング劣化", re.compile(r"コーティング劣化")),
    ("難あり", re.compile(r"難あり")),
    ("訳あり", re.compile(r"訳あり")),
    ("レンズ確認エラー", re.compile(r"レンズ(?:の状態)?を確認してください")),
    ("異音(ギーコガーコ)", re.compile(r"ギーコガーコ")),
)

_OPTICAL_FLAW_RE = re.compile(r"(カビ|小クモリ|クモリ|曇り|くもり)")

_OPTICAL_POSITIVE_RE = re.compile(
    r"(?:あり(?:ます|ました)?(?=$|[^\w]|ので|が|、|。|\s)|あった|"
    r"見られ(?:ます|る|た)?(?!ま?せん|ない)|"
    r"見受けられ(?:ます|る|た)?(?!ま?せん|ない|ず)|"
    r"確認でき(?:ます|る|た)?(?!ま?せん|ない)|"
    r"確認され(?:ます|る|た)?(?!ま?せん|ない)|"
    r"発生|混入|少し|若干|僅か|わずか|うっすら|薄く|薄い|薄カビ|薄クモリ|多数|目立)"
)

_OPTICAL_NEGATION_RE = re.compile(
    r"(?:なし|無し|ありません|ありませんでした|ございません|(?<!少)(?<!問題)ない|(?<!少)なく|"
    r"見当たりません|見当たらない|見られません|見られない|"
    r"見受けられず|見受けられません|見受けられない|"
    r"確認できません|確認されません|感じられません|認められません|"
    r"生じていません|無(?=$|\s|[。\n,、\]】])|×)"
)

_ATTACHMENT_SUFFIX_RE = re.compile(r"^\s*(?:付|つき|付属|込|あり|アリ|セット)")

MIN_CLEAN_COMPS_CONFIDENT = 5
MIN_SAMPLES_FOR_IQR = 8


def _combined_text(title: str, description: str | None) -> str:
    return f"{title}\n{description}" if description else title


def strip_boilerplate(text: str) -> str:
    """Remove shop warranty/return-policy disclaimer sections and exclusion clauses."""
    if not text:
        return ""

    kept_lines: list[str] = []
    in_exclusion_bullets = False

    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            in_exclusion_bullets = False
            kept_lines.append("")
            continue

        if _POLICY_SECTION_HEADER_RE.match(stripped):
            break

        # Handle section headers appended directly after a sentence terminator (e.g. "あり。注意事項").
        inline_header = re.search(r"[。！!]\s*(?:注意事項|当店の保証について|返品[・/]?保証について)\s*$", stripped)
        if inline_header:
            before = stripped[: inline_header.start() + 1].strip()
            if before:
                kept_lines.append(before)
            break

        if _EXCLUSION_LIST_INTRO_RE.search(stripped):
            in_exclusion_bullets = True
            # Keep any sentence on the same line that is NOT a warranty-exclusion clause.
            parts = [p for p in re.split(r"(?<=。)", line) if p and not _INLINE_BOILERPLATE_CLAUSE_RE.search(p)]
            if parts:
                cleaned = "".join(parts).strip()
                if cleaned and not _EXCLUSION_LIST_INTRO_RE.search(cleaned):
                    kept_lines.append(cleaned)
            continue

        if in_exclusion_bullets:
            if _BULLET_LINE_RE.match(stripped):
                continue
            in_exclusion_bullets = False

        if _INLINE_BOILERPLATE_CLAUSE_RE.search(line):
            parts = [p for p in re.split(r"(?<=。)", line) if p and not _INLINE_BOILERPLATE_CLAUSE_RE.search(p)]
            cleaned = "".join(parts).strip()
            if cleaned:
                kept_lines.append(cleaned)
            continue

        kept_lines.append(line)

    return "\n".join(kept_lines)


def _is_power_on_only(text: str) -> bool:
    """Return True if power-on check text represents a power-on-only / partially tested item."""
    if "通電のみ" in text:
        return True
    if "通電確認" not in text and "通電OK" not in text:
        return False

    # Pairings with untested language remain promising junk.
    if any(term in text for term in _UNTESTED_LANGUAGE_TERMS):
        return True

    # Require multiple confirmed functional checks to treat "通電確認済み" as a normal working camera.
    func_hits = sum(1 for term in _FUNCTIONAL_CHECK_TERMS if term in text)
    return func_hits < 2


def parse_shutter_count(title: str, description: str | None = None) -> int | None:
    """Parse actual shutter actuation count from Japanese listing text."""
    raw_text = _combined_text(title, description)
    cleaned = strip_boilerplate(raw_text).translate(_FULLWIDTH_TRANS)

    for match in _SHUTTER_LABELED_RE.finditer(cleaned):
        prefix = cleaned[max(0, match.start() - 10) : match.start()]
        if "耐久" in prefix:
            continue

        label = match.group("label")
        unit = match.group("unit")
        tail = match.group("tail") or ""
        sep = match.group("sep") or ""

        # Bare "シャッター" / "ショット" require an explicit 回/枚 unit to avoid shutter speeds/specs.
        if label in ("シャッター", "ショット") and not unit:
            continue
        # Reject durability phrasing between label and number.
        if "耐久" in sep:
            continue
        if _BAD_SHUTTER_TAIL_RE.match(tail):
            continue
        # Reject ratios like "1/250" immediately before the number.
        if match.start("num") > 0 and cleaned[match.start("num") - 1] in ("/", "／"):
            continue

        value = int(match.group("num").replace(",", ""))
        if 0 <= value <= 1_000_000:
            return value

    for match in _SHUTTER_BRACKETED_RE.finditer(cleaned):
        prefix = cleaned[max(0, match.start() - 10) : match.start()]
        if "耐久" in prefix:
            continue
        value = int(match.group("num").replace(",", ""))
        if 0 <= value <= 1_000_000:
            return value

    return None


def _is_optical_flaw_negated(text: str, start: int, end: int) -> bool:
    """Determine whether an optical mold/haze mention is negated (e.g. カビ・クモリなし)."""
    # Inspect the rest of the current sentence/line up to 24 chars.
    line_end = len(text)
    for delim in ("。", "\n", "！", "!", "；", ";"):
        pos = text.find(delim, end)
        if pos != -1 and pos < line_end:
            line_end = pos
    trailing = text[end : min(line_end, end + 24)]

    def _classify_window(window: str) -> bool | None:
        pos_m = _OPTICAL_POSITIVE_RE.search(window)
        neg_m = _OPTICAL_NEGATION_RE.search(window)
        if pos_m and neg_m:
            return neg_m.start() < pos_m.start()
        if neg_m:
            return True
        if pos_m:
            return False
        return None

    # Prefer the immediate comma-delimited clause so "カビなし、クモリあり" and
    # "カビあり、クモリなし" evaluate each term independently.
    first_clause = trailing.split("、", 1)[0]
    first_verdict = _classify_window(first_clause)
    if first_verdict is not None:
        return first_verdict

    # Fall back across commas for compound lists like "カビ、クモリ見られません".
    trailing_verdict = _classify_window(trailing)
    if trailing_verdict is not None:
        return trailing_verdict

    return False


def extract_flaw_signals(title: str, description: str | None = None) -> tuple[str, ...]:
    """Extract subtle camera/lens flaw warnings after stripping shop boilerplate."""
    text = strip_boilerplate(_combined_text(title, description))
    warnings: list[str] = []

    def _add(label: str) -> None:
        if label not in warnings:
            warnings.append(label)

    for label, pattern in _FLAW_PATTERNS:
        if pattern.search(text):
            _add(label)

    if "動作未確認" in text:
        _add("動作未確認")
    elif "未確認" in text:
        _add("未確認")

    for match in _OPTICAL_FLAW_RE.finditer(text):
        term = match.group(1)
        if not _is_optical_flaw_negated(text, match.start(), match.end()):
            _add(term)

    return tuple(warnings)


def detect_decoy(title: str, description: str | None = None) -> tuple[bool, tuple[str, ...]]:
    """Flag non-hardware decoy listings (empty boxes, manuals, cables, cases, accessories)."""
    # Check title primarily so descriptions mentioning "箱なし" or "ケーブル付属" don't false-positive.
    strict_hits: list[str] = []
    for term in STRICT_DECOY_TERMS:
        if term not in title:
            continue
        if term in ATTACHMENT_GUARDED_DECOY_TERMS:
            # Allow real lenses/cameras whose title merely lists an attached/included accessory
            # (e.g. "M.ZUIKO 12-40mm レンズフード付", "14-42mm EZ 自動開閉キャップ付").
            has_standalone_hit = False
            for m in re.finditer(re.escape(term), title):
                after = title[m.end() : m.end() + 6]
                if not _ATTACHMENT_SUFFIX_RE.match(after):
                    has_standalone_hit = True
                    break
            if not has_standalone_hit:
                continue
        strict_hits.append(term)

    if strict_hits:
        # Prefer more specific hit when one term contains another (e.g. ワイドコンバージョンレンズ).
        deduped = [t for t in strict_hits if not any(t != o and t in o for o in strict_hits)]
        return True, tuple(deduped)

    has_hardware_guard = any(guard in title for guard in HARDWARE_GUARD_TERMS)
    soft_hits = [term for term in SOFT_DECOY_TERMS if term in title]
    if soft_hits and not has_hardware_guard:
        return True, tuple(soft_hits)

    if description:
        desc_strict = [
            term for term in ("空箱", "箱のみ", "説明書のみ", "ケーブルのみ", "ケースのみ")
            if term in description and not has_hardware_guard
        ]
        if desc_strict:
            return True, tuple(desc_strict)

    return False, ()


_HARD_JUNK_NEGATION_RE = re.compile(
    r"^\s*(?:[:：\-－・]|\s)*(?:なし|無し|ありません|ありませんでした|ございません|"
    r"(?:は|も)?見られません|(?:は|も)?見当たりません|(?:は|も)?確認(?:され|でき)ません|"
    r"ない|なく|無(?=$|\s|[。\n,、\]】]))"
)


def _has_unnegated_hard_junk(text: str, term: str) -> bool:
    """Return True if at least one occurrence of `term` is not immediately negated."""
    for match in re.finditer(re.escape(term), text):
        tail = text[match.end() : match.end() + 18]
        # Stop at sentence/line boundary so a later negation on a different phrase doesn't hide a real defect.
        tail = re.split(r"[。\n！!]", tail, maxsplit=1)[0]
        if not _HARD_JUNK_NEGATION_RE.match(tail):
            return True
    return False


def classify_junk(title: str, description: str | None = None) -> tuple[JunkTier, tuple[str, ...]]:
    """Classify a listing as NORMAL, PROMISING_JUNK, or HARD_JUNK."""
    cleaned_desc = strip_boilerplate(description) if description else None
    text = _combined_text(title, cleaned_desc)
    hard_hits = [term for term in HARD_JUNK_TERMS if term in text and _has_unnegated_hard_junk(text, term)]
    if hard_hits:
        return JunkTier.HARD_JUNK, tuple(hard_hits)

    promising_hits: list[str] = []
    for term in PROMISING_JUNK_TERMS:
        if term not in text:
            continue
        if term in ("通電確認", "通電OK") and not _is_power_on_only(text):
            continue
        promising_hits.append(term)

    if promising_hits:
        return JunkTier.PROMISING_JUNK, tuple(promising_hits)

    return JunkTier.NORMAL, ()


def _percentile(sorted_vals: list[int], pct: float) -> float:
    """Linear-interpolated percentile on an already-sorted non-empty list."""
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    pos = (len(sorted_vals) - 1) * pct
    low = int(pos)
    high = min(low + 1, len(sorted_vals) - 1)
    frac = pos - low
    return sorted_vals[low] + (sorted_vals[high] - sorted_vals[low]) * frac


def compute_comp_stats(query: str, sold_listings: list[Listing]) -> CompStats:
    """Compute robust sold-price statistics excluding decoys and IQR outliers."""
    raw_count = len(sold_listings)
    excluded_decoys = 0
    clean_prices: list[int] = []

    for item in sold_listings:
        is_decoy, _ = detect_decoy(item.name, item.description)
        if is_decoy:
            excluded_decoys += 1
            continue
        if item.price > 0:
            clean_prices.append(item.price)

    if not clean_prices:
        return CompStats(
            query=query,
            raw_count=raw_count,
            clean_count=0,
            excluded_decoys=excluded_decoys,
            median_price=None,
            q1_price=None,
            q3_price=None,
            min_price=None,
            max_price=None,
            low_confidence=True,
        )

    sorted_prices = sorted(clean_prices)
    if len(sorted_prices) >= MIN_SAMPLES_FOR_IQR:
        q1_raw = _percentile(sorted_prices, 0.25)
        q3_raw = _percentile(sorted_prices, 0.75)
        iqr = q3_raw - q1_raw
        low_fence = q1_raw - 1.5 * iqr
        high_fence = q3_raw + 1.5 * iqr
        trimmed = [p for p in sorted_prices if low_fence <= p <= high_fence]
        if trimmed:
            sorted_prices = trimmed

    return CompStats(
        query=query,
        raw_count=raw_count,
        clean_count=len(sorted_prices),
        excluded_decoys=excluded_decoys,
        median_price=float(median(sorted_prices)),
        q1_price=_percentile(sorted_prices, 0.25),
        q3_price=_percentile(sorted_prices, 0.75),
        min_price=sorted_prices[0],
        max_price=sorted_prices[-1],
        low_confidence=len(sorted_prices) < MIN_CLEAN_COMPS_CONFIDENT,
    )


def score_listings(
    active_listings: list[Listing],
    comp_stats: CompStats,
    *,
    junk_mode: bool = False,
    source_query: str = "",
    now: datetime | None = None,
) -> list[ScoredListing]:
    """Classify and rank active listings against sold-comp statistics."""
    ref_now = now or datetime.now(timezone.utc)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    fresh_cutoff = ref_now - timedelta(hours=24)
    scored: list[ScoredListing] = []

    for item in active_listings:
        is_decoy, decoy_reasons = detect_decoy(item.name, item.description)
        junk_tier, junk_signals = classify_junk(item.name, item.description)
        shutter_count = parse_shutter_count(item.name, item.description)
        flaw_warnings = extract_flaw_signals(item.name, item.description)

        discount_pct: float | None = None
        if item.price > 0 and comp_stats.median_price and comp_stats.median_price > 0:
            discount_pct = round(((comp_stats.median_price - item.price) / comp_stats.median_price) * 100.0, 1)

        base_score = 0.0
        if discount_pct is not None and not comp_stats.low_confidence:
            base_score = discount_pct

        if junk_mode:
            if junk_tier is JunkTier.PROMISING_JUNK:
                base_score += 12.0
            elif junk_tier is JunkTier.HARD_JUNK:
                base_score -= 25.0
        else:
            if junk_tier is JunkTier.PROMISING_JUNK and (discount_pct or 0.0) >= 25.0:
                base_score += 5.0
            elif junk_tier is JunkTier.HARD_JUNK:
                base_score -= 30.0

        if shutter_count is not None:
            if shutter_count >= 100_000:
                base_score -= 15.0
            elif shutter_count >= 50_000:
                base_score -= 8.0
            elif shutter_count <= 5_000:
                base_score += 4.0
            elif shutter_count <= 15_000:
                base_score += 2.0

        if junk_tier is not JunkTier.HARD_JUNK and flaw_warnings:
            # Avoid double-penalizing untested signals already captured by junk_tier.
            substantive_flaws = [w for w in flaw_warnings if w not in ("動作未確認", "未確認")]
            if substantive_flaws:
                base_score -= min(len(substantive_flaws) * 5.0, 15.0)

        if item.created is not None:
            created_utc = item.created if item.created.tzinfo else item.created.replace(tzinfo=timezone.utc)
            if created_utc >= fresh_cutoff:
                base_score += 5.0

        if is_decoy:
            base_score -= 100.0

        if item.price <= 0:
            base_score -= 100.0

        scored.append(
            ScoredListing(
                listing=item,
                is_decoy=is_decoy,
                decoy_reasons=decoy_reasons,
                junk_tier=junk_tier,
                junk_signals=junk_signals,
                discount_pct=discount_pct,
                deal_score=round(base_score, 1),
                links=build_links(item.id, item.item_type),
                source_query=source_query or comp_stats.query,
                shutter_count=shutter_count,
                flaw_warnings=flaw_warnings,
            )
        )

    scored.sort(key=lambda s: (s.listing.price <= 0, -s.deal_score, s.listing.price))
    return scored
