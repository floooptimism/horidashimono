import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from mercapi.requests import SearchRequestData
from mercapi.util.errors import IncorrectRequestError, ParseAPIResponseError

from jp_deal_finder.cache import SearchCache
from jp_deal_finder.client import (
    MercariClient,
    MercariClientError,
    _build_search_kwargs,
    _coerce_datetime,
)
from jp_deal_finder.models import Listing


def _fake_search_item(item_id: str, name: str, price: int, status: str = "ITEM_STATUS_ON_SALE"):
    return SimpleNamespace(
        id_=item_id,
        name=name,
        price=price,
        status=status,
        thumbnails=["https://example.com/thumb.jpg"],
        created=datetime(2026, 12, 20, 0, 0, tzinfo=timezone.utc),
        updated=datetime(2026, 12, 20, 1, 0, tzinfo=timezone.utc),
        item_type="ITEM_TYPE_MERCARI",
        seller_id="s1",
    )


class FakeMercapi:
    def __init__(self, pages_by_call=None, item_responses=None, fail_times=0, delay=0.0, include_meta=True):
        self.pages_by_call = pages_by_call or {}
        self.item_responses = item_responses or {}
        self.fail_times = fail_times
        self.delay = delay
        self.include_meta = include_meta
        self.search_calls = []
        self.item_calls = []
        self.in_flight = 0
        self.max_in_flight = 0

    async def search(self, query, **kwargs):
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            if self.delay > 0:
                await asyncio.sleep(self.delay)
            self.search_calls.append((query, kwargs))
            if self.fail_times > 0:
                self.fail_times -= 1
                raise RuntimeError("429 Too Many Requests")

            status = kwargs.get("status")
            is_sold = bool(status and any("SOLD" in str(s) for s in status))
            pages = self.pages_by_call.get((query, is_sold), [[]])

            def _make_page(idx: int):
                items = pages[idx] if idx < len(pages) else []
                has_next = idx + 1 < len(pages)

                async def _next_page():
                    if not has_next:
                        raise IncorrectRequestError(
                            "Cannot fetch new page of search results, you are probably on the last page"
                        )
                    return _make_page(idx + 1)

                page_kwargs = {"items": items, "next_page": _next_page}
                if self.include_meta:
                    page_kwargs["meta"] = SimpleNamespace(
                        next_page_token=f"token-{idx + 1}" if has_next else ""
                    )
                return SimpleNamespace(**page_kwargs)

            return _make_page(0)
        finally:
            self.in_flight -= 1

    async def item(self, item_id):
        self.item_calls.append(item_id)
        resp = self.item_responses.get(item_id)
        if isinstance(resp, Exception):
            raise resp
        return resp


def test_build_search_kwargs_matches_mercapi_enums():
    active_kwargs = _build_search_kwargs(sold=False, price_min=1000, price_max=15000)
    assert active_kwargs == {
        "status": [SearchRequestData.Status.STATUS_ON_SALE],
        "sort_by": SearchRequestData.SortBy.SORT_CREATED_TIME,
        "sort_order": SearchRequestData.SortOrder.ORDER_DESC,
        "price_min": 1000,
        "price_max": 15000,
    }

    sold_kwargs = _build_search_kwargs(sold=True, price_min=None, price_max=None)
    assert sold_kwargs == {
        "status": [SearchRequestData.Status.STATUS_SOLD_OUT],
        "sort_by": SearchRequestData.SortBy.SORT_CREATED_TIME,
        "sort_order": SearchRequestData.SortOrder.ORDER_DESC,
    }


@pytest.mark.asyncio
async def test_fetch_search_pair_uses_cache_on_second_call(tmp_path):
    fake_api = FakeMercapi(
        pages_by_call={
            ("オリンパス XA ジャンク", False): [[_fake_search_item("a1", "オリンパス XA ジャンク", 5000)]],
            ("オリンパス XA", True): [[_fake_search_item("s1", "オリンパス XA", 10000, "ITEM_STATUS_SOLD_OUT")]],
        }
    )
    cache = SearchCache(tmp_path / "cache.db")
    client = MercariClient(api=fake_api, cache=cache, retry_base_delay=0.0, item_delay_range=(0.0, 0.0))

    first = await client.fetch_search_pair("オリンパス XA ジャンク", "オリンパス XA", limit=20)
    assert len(first.active) == 1
    assert len(first.sold) == 1
    assert first.active_from_cache is False
    assert first.sold_from_cache is False

    second = await client.fetch_search_pair("オリンパス XA ジャンク", "オリンパス XA", limit=20)
    assert second.active_from_cache is True
    assert second.sold_from_cache is True
    assert len(fake_api.search_calls) == 2

    third = await client.fetch_search_pair("オリンパス XA ジャンク", "オリンパス XA", limit=20, no_cache=True)
    assert third.active_from_cache is False
    assert third.sold_from_cache is False
    assert len(fake_api.search_calls) == 4


@pytest.mark.asyncio
async def test_search_paginates_up_to_limit_and_retries_transient_errors(tmp_path):
    page1 = [_fake_search_item("m1", "Item 1", 1000), _fake_search_item("m2", "Item 2", 2000)]
    page2 = [_fake_search_item("m3", "Item 3", 3000), _fake_search_item("m4", "Item 4", 4000)]
    fake_api = FakeMercapi(
        pages_by_call={("GB", False): [page1, page2]},
        fail_times=1,
    )
    client = MercariClient(
        api=fake_api,
        cache=SearchCache(tmp_path / "cache.db"),
        retry_base_delay=0.0,
        item_delay_range=(0.0, 0.0),
    )

    items, from_cache = await client.search("GB", sold=False, limit=3)
    assert from_cache is False
    assert [i.id for i in items] == ["m1", "m2", "m3"]


@pytest.mark.asyncio
async def test_search_raises_client_error_after_max_retries(tmp_path):
    fake_api = FakeMercapi(fail_times=5)
    client = MercariClient(
        api=fake_api,
        cache=SearchCache(tmp_path / "cache.db"),
        max_retries=2,
        retry_base_delay=0.0,
    )
    with pytest.raises(MercariClientError):
        await client.search("GB", sold=False, limit=10)


@pytest.mark.asyncio
async def test_search_enforces_concurrency_cap(tmp_path):
    fake_api = FakeMercapi(delay=0.02)
    client = MercariClient(
        api=fake_api,
        cache=SearchCache(tmp_path / "cache.db"),
        max_concurrency=3,
        retry_base_delay=0.0,
    )
    await asyncio.gather(*(client.search(f"q{i}", sold=False, limit=5) for i in range(6)))
    assert fake_api.max_in_flight <= 3


@pytest.mark.asyncio
async def test_get_item_returns_none_on_403_deleted_and_enriches_others(tmp_path):
    full_ok = SimpleNamespace(
        id_="m1",
        name="オリンパス XA",
        price=5000,
        status="ITEM_STATUS_ON_SALE",
        photos=["https://example.com/full.jpg"],
        created=datetime(2026, 12, 20, 0, 0, tzinfo=timezone.utc),
        updated=None,
        item_type="ITEM_TYPE_MERCARI",
        seller=SimpleNamespace(id_="seller-99"),
        description="通電確認のみ 充電器なし",
        num_likes=2,
    )
    fake_api = FakeMercapi(
        item_responses={
            "m1": full_ok,
            "m2": RuntimeError("403 Forbidden: item deleted"),
        }
    )
    client = MercariClient(
        api=fake_api,
        cache=SearchCache(tmp_path / "cache.db"),
        retry_base_delay=0.0,
        item_delay_range=(0.0, 0.0),
    )

    assert await client.get_item("m2") is None
    enriched = await client.enrich_items(
        [
            Listing(id="m1", name="オリンパス XA", price=5000, status="ITEM_STATUS_ON_SALE", thumbnails=(), created=None, updated=None),
            Listing(id="m2", name="Missing", price=4000, status="ITEM_STATUS_ON_SALE", thumbnails=(), created=None, updated=None),
        ],
        count=2,
    )
    assert enriched[0].description == "通電確認のみ 充電器なし"
    assert enriched[0].num_likes == 2
    assert enriched[0].seller_id == "seller-99"
    assert enriched[1].description is None


@pytest.mark.asyncio
async def test_search_stops_cleanly_when_total_results_below_limit(tmp_path):
    page1 = [_fake_search_item("m1", "Item 1", 1000), _fake_search_item("m2", "Item 2", 2000)]
    page2 = [_fake_search_item("m3", "Item 3", 3000)]

    # With meta.next_page_token == "" on last page (normal mercapi behavior)
    fake_api = FakeMercapi(pages_by_call={("XA", False): [page1, page2]}, include_meta=True)
    client = MercariClient(
        api=fake_api,
        cache=SearchCache(tmp_path / "cache1.db"),
        retry_base_delay=0.0,
    )
    items, from_cache = await client.search("XA", sold=False, limit=10)
    assert from_cache is False
    assert [i.id for i in items] == ["m1", "m2", "m3"]

    # Without meta attribute: next_page() raises IncorrectRequestError and ends pagination cleanly
    fake_api_no_meta = FakeMercapi(pages_by_call={("XA", False): [page1, page2]}, include_meta=False)
    client_no_meta = MercariClient(
        api=fake_api_no_meta,
        cache=SearchCache(tmp_path / "cache2.db"),
        retry_base_delay=0.0,
    )
    items2, _ = await client_no_meta.search("XA", sold=False, limit=10)
    assert [i.id for i in items2] == ["m1", "m2", "m3"]


def test_coerce_datetime_converts_naive_local_datetime_to_utc():
    ts = 1766192400
    naive_local = datetime.fromtimestamp(ts)
    expected_utc = datetime.fromtimestamp(ts, tz=timezone.utc)

    assert _coerce_datetime(naive_local) == expected_utc
    assert _coerce_datetime(expected_utc) == expected_utc
    assert _coerce_datetime(naive_local.isoformat()) == expected_utc


@pytest.mark.asyncio
async def test_get_item_treats_keyerror_and_parse_error_as_missing_and_enrich_resilience(tmp_path):
    # Real mercapi.models.item.Item has no item_type attribute
    full_m3 = SimpleNamespace(
        id_="m3",
        name="オリンパス XA2",
        price=7500,
        status="ITEM_STATUS_ON_SALE",
        photos=["https://example.com/m3.jpg"],
        created=datetime(2026, 12, 20, 0, 0, tzinfo=timezone.utc),
        updated=None,
        seller=SimpleNamespace(id_="seller-3"),
        description="シャッター切れます",
        num_likes=5,
    )
    fake_api = FakeMercapi(
        item_responses={
            "m_key": KeyError("data"),
            "m_parse": ParseAPIResponseError("bad payload"),
            "m_err": RuntimeError("500 Internal Server Error"),
            "m3": full_m3,
        }
    )
    client = MercariClient(
        api=fake_api,
        cache=SearchCache(tmp_path / "cache.db"),
        max_retries=2,
        retry_base_delay=0.0,
        item_delay_range=(0.0, 0.0),
    )

    assert await client.get_item("m_key") is None
    assert await client.get_item("m_parse") is None
    # KeyError / ParseAPIResponseError should not be retried
    assert fake_api.item_calls == ["m_key", "m_parse"]

    listings = [
        Listing(
            id="shop1",
            name="Shop Item",
            price=8000,
            status="ITEM_STATUS_ON_SALE",
            thumbnails=(),
            created=None,
            updated=None,
            item_type="ITEM_TYPE_BEYOND",
        ),
        Listing(
            id="m_err",
            name="Transient Error Item",
            price=4000,
            status="ITEM_STATUS_ON_SALE",
            thumbnails=(),
            created=None,
            updated=None,
        ),
        Listing(
            id="m3",
            name="オリンパス XA2",
            price=7500,
            status="ITEM_STATUS_ON_SALE",
            thumbnails=(),
            created=None,
            updated=None,
            item_type="ITEM_TYPE_CUSTOM",
        ),
    ]
    enriched = await client.enrich_items(listings, count=3)

    assert enriched[0].item_type == "ITEM_TYPE_BEYOND"
    assert "shop1" not in fake_api.item_calls
    assert enriched[1].description is None
    assert enriched[2].description == "シャッター切れます"
    assert enriched[2].item_type == "ITEM_TYPE_CUSTOM"
