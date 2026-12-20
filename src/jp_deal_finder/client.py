from __future__ import annotations

import asyncio
import random
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from jp_deal_finder.cache import ACTIVE_TTL_SECONDS, SOLD_TTL_SECONDS, SearchCache
from jp_deal_finder.models import Listing


class MercariClientError(Exception):
    """Raised when Mercari JP requests fail after retries."""


@dataclass(frozen=True)
class SearchPairResult:
    active: list[Listing]
    sold: list[Listing]
    active_from_cache: bool
    sold_from_cache: bool


def _coerce_datetime(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.astimezone(timezone.utc)
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, tz=timezone.utc)
    if isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value)
            return dt if dt.tzinfo else dt.astimezone(timezone.utc)
        except ValueError:
            return None
    return None


def _to_listing(raw: Any, fallback_status: str = "ITEM_STATUS_ON_SALE") -> Listing:
    item_id = getattr(raw, "id_", None) or getattr(raw, "id", "")
    thumbnails = getattr(raw, "thumbnails", None) or getattr(raw, "photos", None) or ()
    seller = getattr(raw, "seller", None)
    seller_id = getattr(raw, "seller_id", None) or (getattr(seller, "id_", None) if seller else None)
    return Listing(
        id=str(item_id),
        name=str(getattr(raw, "name", "")),
        price=int(getattr(raw, "price", 0) or 0),
        status=str(getattr(raw, "status", fallback_status) or fallback_status),
        thumbnails=tuple(str(u) for u in thumbnails),
        created=_coerce_datetime(getattr(raw, "created", None)),
        updated=_coerce_datetime(getattr(raw, "updated", None)),
        item_type=str(getattr(raw, "item_type", "ITEM_TYPE_MERCARI") or "ITEM_TYPE_MERCARI"),
        seller_id=str(seller_id) if seller_id is not None else None,
        description=getattr(raw, "description", None),
        num_likes=getattr(raw, "num_likes", None),
    )


def _is_not_found_or_forbidden(exc: Exception) -> bool:
    if isinstance(exc, KeyError) or exc.__class__.__name__ == "ParseAPIResponseError":
        return True
    text = str(exc).lower()
    return "403" in text or "404" in text or "forbidden" in text or "not found" in text or "deleted" in text


def _is_end_of_pagination(exc: Exception) -> bool:
    return exc.__class__.__name__ == "IncorrectRequestError"


def _build_search_kwargs(
    *,
    sold: bool,
    price_min: int | None,
    price_max: int | None,
) -> dict[str, Any]:
    from mercapi.requests import SearchRequestData

    status_enum = (
        SearchRequestData.Status.STATUS_SOLD_OUT
        if sold
        else SearchRequestData.Status.STATUS_ON_SALE
    )
    kwargs: dict[str, Any] = {
        "status": [status_enum],
        "sort_by": SearchRequestData.SortBy.SORT_CREATED_TIME,
        "sort_order": SearchRequestData.SortOrder.ORDER_DESC,
    }
    if price_min is not None:
        kwargs["price_min"] = price_min
    if price_max is not None:
        kwargs["price_max"] = price_max
    return kwargs


class MercariClient:
    """Async Mercari JP client with caching, concurrency limits, and retry backoff."""

    def __init__(
        self,
        api: Any | None = None,
        cache: SearchCache | None = None,
        max_concurrency: int = 3,
        max_retries: int = 3,
        retry_base_delay: float = 0.5,
        item_delay_range: tuple[float, float] = (0.3, 0.6),
    ) -> None:
        self._api = api
        self.cache = cache or SearchCache()
        self._semaphore = asyncio.Semaphore(max_concurrency)
        self.max_retries = max_retries
        self.retry_base_delay = retry_base_delay
        self.item_delay_range = item_delay_range

    def _get_api(self) -> Any:
        if self._api is None:
            from mercapi import Mercapi

            self._api = Mercapi()
        return self._api

    async def _call_with_retry(
        self,
        fn: Any,
        *args: Any,
        return_none_if: Callable[[Exception], bool] | None = None,
        error_context: str = "Mercari request",
        **kwargs: Any,
    ) -> Any:
        last_exc: Exception | None = None
        for attempt in range(self.max_retries):
            try:
                async with self._semaphore:
                    return await fn(*args, **kwargs)
            except Exception as exc:  # noqa: BLE001
                if return_none_if is not None and return_none_if(exc):
                    return None
                last_exc = exc
                if attempt + 1 >= self.max_retries:
                    break
                delay = self.retry_base_delay * (2**attempt)
                if delay > 0:
                    await asyncio.sleep(delay)
        raise MercariClientError(
            f"{error_context} failed after {self.max_retries} attempts: {last_exc}"
        ) from last_exc

    async def search(
        self,
        keyword: str,
        *,
        sold: bool = False,
        price_min: int | None = None,
        price_max: int | None = None,
        limit: int = 60,
        no_cache: bool = False,
    ) -> tuple[list[Listing], bool]:
        status_label = "STATUS_SOLD_OUT" if sold else "STATUS_ON_SALE"
        ttl = SOLD_TTL_SECONDS if sold else ACTIVE_TTL_SECONDS
        cache_key = self.cache.make_key(keyword, status_label, price_min, price_max, limit)

        if not no_cache:
            cached = self.cache.get(cache_key, ttl)
            if cached is not None:
                return cached, True

        api = self._get_api()
        search_kwargs = _build_search_kwargs(sold=sold, price_min=price_min, price_max=price_max)
        page = await self._call_with_retry(api.search, keyword, **search_kwargs)

        listings: list[Listing] = []
        seen_ids: set[str] = set()
        fallback_status = "ITEM_STATUS_SOLD_OUT" if sold else "ITEM_STATUS_ON_SALE"

        while page is not None and len(listings) < limit:
            page_items = getattr(page, "items", None) or []
            if not page_items:
                break
            for raw in page_items:
                item = _to_listing(raw, fallback_status=fallback_status)
                if item.id and item.id not in seen_ids:
                    seen_ids.add(item.id)
                    listings.append(item)
                if len(listings) >= limit:
                    break
            if len(listings) >= limit:
                break
            meta = getattr(page, "meta", None)
            if meta is not None and not getattr(meta, "next_page_token", None):
                break
            next_page_fn = getattr(page, "next_page", None)
            if not callable(next_page_fn):
                break
            page = await self._call_with_retry(
                next_page_fn,
                return_none_if=_is_end_of_pagination,
                error_context="Fetching next search page",
            )

        self.cache.set(cache_key, listings)
        return listings, False

    async def fetch_search_pair(
        self,
        active_keyword: str,
        sold_keyword: str,
        *,
        price_min: int | None = None,
        price_max: int | None = None,
        limit: int = 60,
        no_cache: bool = False,
    ) -> SearchPairResult:
        (active, active_cached), (sold, sold_cached) = await asyncio.gather(
            self.search(
                active_keyword,
                sold=False,
                price_min=price_min,
                price_max=price_max,
                limit=limit,
                no_cache=no_cache,
            ),
            self.search(
                sold_keyword,
                sold=True,
                price_min=None,
                price_max=None,
                limit=limit,
                no_cache=no_cache,
            ),
        )
        return SearchPairResult(
            active=active,
            sold=sold,
            active_from_cache=active_cached,
            sold_from_cache=sold_cached,
        )

    async def get_item(self, item_id: str) -> Listing | None:
        api = self._get_api()
        raw = await self._call_with_retry(
            api.item,
            item_id,
            return_none_if=_is_not_found_or_forbidden,
            error_context=f"Fetching item {item_id}",
        )
        return _to_listing(raw) if raw is not None else None

    async def enrich_items(self, listings: list[Listing], count: int) -> list[Listing]:
        """Fetch full descriptions for the top `count` listings with polite pacing."""
        if count <= 0 or not listings:
            return list(listings)

        updated = list(listings)
        target_count = min(count, len(updated))
        lo, hi = self.item_delay_range
        fetched_any = False

        for idx in range(target_count):
            item_type_upper = updated[idx].item_type.upper()
            if "BEYOND" in item_type_upper or "SHOP" in item_type_upper:
                continue
            if fetched_any and hi > 0:
                await asyncio.sleep(random.uniform(lo, hi))
            fetched_any = True
            try:
                full = await self.get_item(updated[idx].id)
            except MercariClientError:
                continue
            if full is not None:
                updated[idx] = Listing(
                    id=updated[idx].id,
                    name=full.name or updated[idx].name,
                    price=full.price or updated[idx].price,
                    status=full.status or updated[idx].status,
                    thumbnails=full.thumbnails or updated[idx].thumbnails,
                    created=full.created or updated[idx].created,
                    updated=full.updated or updated[idx].updated,
                    item_type=updated[idx].item_type or full.item_type,
                    seller_id=full.seller_id or updated[idx].seller_id,
                    description=full.description,
                    num_likes=full.num_likes,
                )
        return updated
