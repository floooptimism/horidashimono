from __future__ import annotations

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
    "通電不可",
    "不動",
    "破損",
    "割れて",
    "ジャンク完全",
    "カビ多数",
    "バルサム切れ",
    "シャッター切れず",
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

MIN_CLEAN_COMPS_CONFIDENT = 5
MIN_SAMPLES_FOR_IQR = 8


def _combined_text(title: str, description: str | None) -> str:
    return f"{title}\n{description}" if description else title


def detect_decoy(title: str, description: str | None = None) -> tuple[bool, tuple[str, ...]]:
    """Flag non-hardware decoy listings (empty boxes, manuals, cables, cases)."""
    # Check title primarily so descriptions mentioning "箱なし" or "ケーブル付属" don't false-positive.
    strict_hits = [term for term in STRICT_DECOY_TERMS if term in title]
    if strict_hits:
        return True, tuple(strict_hits)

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


def classify_junk(title: str, description: str | None = None) -> tuple[JunkTier, tuple[str, ...]]:
    """Classify a listing as NORMAL, PROMISING_JUNK, or HARD_JUNK."""
    text = _combined_text(title, description)
    hard_hits = [term for term in HARD_JUNK_TERMS if term in text]
    if hard_hits:
        return JunkTier.HARD_JUNK, tuple(hard_hits)

    promising_hits = [term for term in PROMISING_JUNK_TERMS if term in text]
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
            )
        )

    scored.sort(key=lambda s: (s.listing.price <= 0, -s.deal_score, s.listing.price))
    return scored
