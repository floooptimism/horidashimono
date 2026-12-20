from datetime import datetime, timezone

from jp_deal_finder.links import build_links
from jp_deal_finder.models import CompStats, ItemLinks, JunkTier, Listing, ScoredListing


def test_listing_roundtrip_serialization():
    dt = datetime(2026, 12, 19, 10, 30, 0, tzinfo=timezone.utc)
    listing = Listing(
        id="m12345678901",
        name="ゲームボーイポケット 本体",
        price=4500,
        status="ITEM_STATUS_ON_SALE",
        thumbnails=("https://static.mercdn.net/thumb/m12345678901_1.jpg",),
        created=dt,
        updated=dt,
        item_type="ITEM_TYPE_MERCARI",
        seller_id="seller-1",
        description="動作未確認です",
        num_likes=3,
    )

    raw = listing.to_dict()
    restored = Listing.from_dict(raw)
    assert restored == listing


def test_listing_roundtrip_with_none_timestamps():
    listing = Listing(
        id="m999",
        name="Olympus XA",
        price=12000,
        status="ITEM_STATUS_SOLD_OUT",
        thumbnails=(),
        created=None,
        updated=None,
    )
    assert Listing.from_dict(listing.to_dict()) == listing


def test_build_links_for_standard_mercari_item():
    links = build_links("m90925725213", "ITEM_TYPE_MERCARI")
    assert links == ItemLinks(
        mercari="https://jp.mercari.com/item/m90925725213",
        buyee="https://buyee.jp/mercari/item/m90925725213",
        onemall="https://onemall.jp",
    )


def test_build_links_for_mercari_shops_item():
    links = build_links("abcShop123", "ITEM_TYPE_BEYOND")
    assert links == ItemLinks(
        mercari="https://jp.mercari.com/shops/product/abcShop123",
        buyee=None,
        onemall="https://onemall.jp",
    )


def test_scored_listing_and_comp_stats_construction():
    listing = Listing(
        id="m1",
        name="Test",
        price=3000,
        status="ITEM_STATUS_ON_SALE",
        thumbnails=(),
        created=None,
        updated=None,
    )
    stats = CompStats(
        query="ゲームボーイ",
        raw_count=10,
        clean_count=8,
        excluded_decoys=2,
        median_price=6000.0,
        q1_price=5000.0,
        q3_price=7500.0,
        min_price=4000,
        max_price=9000,
        low_confidence=False,
    )
    scored = ScoredListing(
        listing=listing,
        is_decoy=False,
        decoy_reasons=(),
        junk_tier=JunkTier.PROMISING_JUNK,
        junk_signals=("動作未確認",),
        discount_pct=50.0,
        deal_score=62.0,
        links=build_links("m1"),
        source_query="ゲームボーイ",
    )
    assert stats.low_confidence is False
    assert scored.junk_tier is JunkTier.PROMISING_JUNK
