from datetime import datetime, timezone
from pathlib import Path

from jp_deal_finder.cache import (
    ACTIVE_TTL_SECONDS,
    SOLD_TTL_SECONDS,
    SearchCache,
    default_cache_path,
)
from jp_deal_finder.models import Listing


def _sample_listing(item_id: str) -> Listing:
    return Listing(
        id=item_id,
        name="ゲームボーイポケット",
        price=4800,
        status="ITEM_STATUS_ON_SALE",
        thumbnails=("https://example.com/1.jpg",),
        created=datetime(2026, 12, 20, 1, 0, tzinfo=timezone.utc),
        updated=None,
    )


def test_default_cache_path_and_env_override(monkeypatch, tmp_path):
    monkeypatch.delenv("JP_DEAL_FINDER_CACHE", raising=False)
    assert default_cache_path() == Path.home() / ".cache" / "jp-deal-finder" / "cache.db"

    override = tmp_path / "custom" / "my_cache.db"
    monkeypatch.setenv("JP_DEAL_FINDER_CACHE", str(override))
    assert default_cache_path() == override


def test_cache_set_get_and_expiry(tmp_path):
    cache = SearchCache(tmp_path / "cache.db")
    key = cache.make_key("ゲームボーイ", "STATUS_ON_SALE", None, 10000, 60)
    listings = [_sample_listing("m1"), _sample_listing("m2")]

    assert cache.get(key, ACTIVE_TTL_SECONDS, now=1000.0) is None
    cache.set(key, listings, now=1000.0)

    assert cache.get(key, ACTIVE_TTL_SECONDS, now=1500.0) == listings
    assert cache.get(key, ACTIVE_TTL_SECONDS, now=1000.0 + ACTIVE_TTL_SECONDS + 1) is None


def test_cache_sold_ttl_longer_than_active_ttl(tmp_path):
    cache = SearchCache(tmp_path / "cache.db")
    key = cache.make_key("オリンパス XA", "STATUS_SOLD_OUT", None, None, 60)
    listings = [_sample_listing("m9")]
    cache.set(key, listings, now=1000.0)

    # Expired for active TTL, still valid for sold TTL
    assert cache.get(key, ACTIVE_TTL_SECONDS, now=3000.0) is None
    assert cache.get(key, SOLD_TTL_SECONDS, now=3000.0) == listings


def test_cache_overwrite_and_clear(tmp_path):
    cache = SearchCache(tmp_path / "cache.db")
    key = cache.make_key("walkman", "STATUS_ON_SALE", None, None, 30)
    cache.set(key, [_sample_listing("m1")], now=100.0)
    cache.set(key, [_sample_listing("m2")], now=200.0)

    assert [x.id for x in cache.get(key, ACTIVE_TTL_SECONDS, now=250.0) or []] == ["m2"]
    deleted = cache.clear()
    assert deleted == 1
    assert cache.get(key, ACTIVE_TTL_SECONDS, now=250.0) is None
