from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from jp_deal_finder.models import Listing

ACTIVE_TTL_SECONDS = 15 * 60
SOLD_TTL_SECONDS = 6 * 60 * 60


def default_cache_path() -> Path:
    env_override = os.environ.get("JP_DEAL_FINDER_CACHE")
    if env_override:
        return Path(env_override).expanduser()
    return Path.home() / ".cache" / "jp-deal-finder" / "cache.db"


class SearchCache:
    """SQLite cache for Mercari JP search snapshots and sold-comp baselines."""

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else default_cache_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path)

    def _init_db(self) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS search_cache (
                    cache_key TEXT PRIMARY KEY,
                    payload_json TEXT NOT NULL,
                    fetched_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS fx_cache (
                    base_currency TEXT PRIMARY KEY,
                    rates_json TEXT NOT NULL,
                    fetched_at REAL NOT NULL
                )
                """
            )

    @staticmethod
    def make_key(
        jp_query: str,
        status: str,
        price_min: int | None,
        price_max: int | None,
        limit: int,
    ) -> str:
        canonical = json.dumps(
            {
                "q": jp_query,
                "status": status,
                "price_min": price_min,
                "price_max": price_max,
                "limit": limit,
            },
            ensure_ascii=False,
            sort_keys=True,
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def get(
        self,
        cache_key: str,
        ttl_seconds: int,
        now: float | None = None,
    ) -> list[Listing] | None:
        current = time.time() if now is None else now
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT payload_json, fetched_at FROM search_cache WHERE cache_key = ?",
                (cache_key,),
            ).fetchone()
        if row is None:
            return None
        payload_json, fetched_at = row
        if (current - float(fetched_at)) > ttl_seconds:
            return None
        raw_items = json.loads(payload_json)
        return [Listing.from_dict(item) for item in raw_items]

    def set(
        self,
        cache_key: str,
        listings: list[Listing],
        now: float | None = None,
    ) -> None:
        current = time.time() if now is None else now
        payload_json = json.dumps([item.to_dict() for item in listings], ensure_ascii=False)
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT INTO search_cache (cache_key, payload_json, fetched_at)
                VALUES (?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    payload_json = excluded.payload_json,
                    fetched_at = excluded.fetched_at
                """,
                (cache_key, payload_json, current),
            )

    def get_fx_rates(
        self,
        base_currency: str,
        ttl_seconds: int | None,
        now: float | None = None,
    ) -> dict[str, float] | None:
        current = time.time() if now is None else now
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT rates_json, fetched_at FROM fx_cache WHERE base_currency = ?",
                (base_currency.upper(),),
            ).fetchone()
        if row is None:
            return None
        rates_json, fetched_at = row
        if ttl_seconds is not None and (current - float(fetched_at)) > ttl_seconds:
            return None
        raw = json.loads(rates_json)
        return {str(k).upper(): float(v) for k, v in raw.items()}

    def set_fx_rates(
        self,
        base_currency: str,
        rates: dict[str, float],
        now: float | None = None,
    ) -> None:
        current = time.time() if now is None else now
        rates_json = json.dumps({str(k).upper(): float(v) for k, v in rates.items()})
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT INTO fx_cache (base_currency, rates_json, fetched_at)
                VALUES (?, ?, ?)
                ON CONFLICT(base_currency) DO UPDATE SET
                    rates_json = excluded.rates_json,
                    fetched_at = excluded.fetched_at
                """,
                (base_currency.upper(), rates_json, current),
            )

    def clear(self) -> int:
        with closing(self._connect()) as conn, conn:
            cur_search = conn.execute("DELETE FROM search_cache")
            cur_fx = conn.execute("DELETE FROM fx_cache")
            return int(cur_search.rowcount or 0) + int(cur_fx.rowcount or 0)
