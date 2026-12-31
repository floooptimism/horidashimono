from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Any


class JunkTier(str, Enum):
    NORMAL = "normal"
    PROMISING_JUNK = "promising_junk"
    HARD_JUNK = "hard_junk"


@dataclass(frozen=True)
class ItemLinks:
    mercari: str
    buyee: str | None
    onemall: str


@dataclass(frozen=True)
class Listing:
    id: str
    name: str
    price: int
    status: str
    thumbnails: tuple[str, ...]
    created: datetime | None
    updated: datetime | None
    item_type: str = "ITEM_TYPE_MERCARI"
    seller_id: str | None = None
    description: str | None = None
    num_likes: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "price": self.price,
            "status": self.status,
            "thumbnails": list(self.thumbnails),
            "created": self.created.isoformat() if self.created is not None else None,
            "updated": self.updated.isoformat() if self.updated is not None else None,
            "item_type": self.item_type,
            "seller_id": self.seller_id,
            "description": self.description,
            "num_likes": self.num_likes,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Listing:
        created_raw = data.get("created")
        updated_raw = data.get("updated")
        return cls(
            id=str(data["id"]),
            name=str(data["name"]),
            price=int(data["price"]),
            status=str(data["status"]),
            thumbnails=tuple(data.get("thumbnails") or ()),
            created=datetime.fromisoformat(created_raw) if created_raw else None,
            updated=datetime.fromisoformat(updated_raw) if updated_raw else None,
            item_type=str(data.get("item_type") or "ITEM_TYPE_MERCARI"),
            seller_id=data.get("seller_id"),
            description=data.get("description"),
            num_likes=data.get("num_likes"),
        )


@dataclass(frozen=True)
class CompStats:
    query: str
    raw_count: int
    clean_count: int
    excluded_decoys: int
    median_price: float | None
    q1_price: float | None
    q3_price: float | None
    min_price: int | None
    max_price: int | None
    low_confidence: bool


@dataclass(frozen=True)
class ScoredListing:
    listing: Listing
    is_decoy: bool
    decoy_reasons: tuple[str, ...]
    junk_tier: JunkTier
    junk_signals: tuple[str, ...]
    discount_pct: float | None
    deal_score: float
    links: ItemLinks
    source_query: str = ""
    shutter_count: int | None = None
    flaw_warnings: tuple[str, ...] = ()
