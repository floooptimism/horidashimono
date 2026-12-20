# JP Deal Finder Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build `jp-deals`, a local Python CLI tool that queries Mercari Japan via `mercapi`, computes clean sold-comp baselines, detects promising untested/junk bargains, renders a ranked `rich` terminal table plus a self-contained filterable HTML photo report, and links directly to Mercari JP, Buyee, and OneMall.jp.

**Architecture:** Modular Python package (`src/jp_deal_finder/`) with strict separation between pure domain logic (`models.py`, `links.py`, `keywords.py`, `scoring.py`), I/O adapters (`cache.py`, `client.py`), presentation (`render.py`), and CLI orchestration (`cli.py`). Every module is independently unit-tested offline using `pytest` without live network calls.

**Tech Stack:** Python 3.12 (`uv`), `mercapi`, `rich`, `deep-translator`, `sqlite3` (stdlib), `argparse` (stdlib), `pytest`, `pytest-asyncio`.

**Spec:** `docs/superpowers/specs/2026-12-20-jp-deal-finder-design.md`

## Global Constraints

- Project root: `/home/chris/Code/projects/jp-deal-finder`
- Python version: `3.11`–`3.13`, pinned to `3.12` in `.python-version` (`requires-python = ">=3.11,<3.14"`)
- Console script name: `jp-deals` pointing to `jp_deal_finder.cli:main`
- Cache default path: `~/.cache/jp-deal-finder/cache.db` (overrideable via `JP_DEAL_FINDER_CACHE` env var or `--cache-path`)
- Cache TTLs: 6 hours (`21600` seconds) for `STATUS_SOLD_OUT` comps; 15 minutes (`900` seconds) for `STATUS_ON_SALE` active listings
- Low-confidence threshold: `clean_count < 5` sets `CompStats.low_confidence = True`
- Concurrency cap: `asyncio.Semaphore(3)` in `MercariClient`
- All user/listing text interpolated into HTML reports MUST be escaped with `html.escape`
- All tests MUST pass offline with zero live Mercari HTTP calls (`uv run pytest -v`)

---

### Task 1: Project Scaffold, Models & Outbound Links

**Files:**
- Create: `.python-version`
- Create: `.gitignore`
- Create: `pyproject.toml`
- Create: `src/jp_deal_finder/__init__.py`
- Create: `src/jp_deal_finder/models.py`
- Create: `src/jp_deal_finder/links.py`
- Test: `tests/test_models_and_links.py`

**Interfaces:**
- Consumes: none (foundation task)
- Produces:
  - `jp_deal_finder.models.JunkTier` (`Enum`: `NORMAL = "normal"`, `PROMISING_JUNK = "promising_junk"`, `HARD_JUNK = "hard_junk"`)
  - `jp_deal_finder.models.ItemLinks(mercari: str, buyee: str | None, onemall: str)`
  - `jp_deal_finder.models.Listing(id: str, name: str, price: int, status: str, thumbnails: tuple[str, ...], created: datetime | None, updated: datetime | None, item_type: str = "ITEM_TYPE_MERCARI", seller_id: str | None = None, description: str | None = None, num_likes: int | None = None)` with `.to_dict()` and `Listing.from_dict(data)`
  - `jp_deal_finder.models.CompStats(query: str, raw_count: int, clean_count: int, excluded_decoys: int, median_price: float | None, q1_price: float | None, q3_price: float | None, min_price: int | None, max_price: int | None, low_confidence: bool)`
  - `jp_deal_finder.models.ScoredListing(listing: Listing, is_decoy: bool, decoy_reasons: tuple[str, ...], junk_tier: JunkTier, junk_signals: tuple[str, ...], discount_pct: float | None, deal_score: float, links: ItemLinks, source_query: str = "")`
  - `jp_deal_finder.links.build_links(item_id: str, item_type: str = "ITEM_TYPE_MERCARI") -> ItemLinks`

- [ ] **Step 1: Create project config files (`.python-version`, `.gitignore`, `pyproject.toml`, `src/jp_deal_finder/__init__.py`)**

Create `.python-version`:
```text
3.12
```

Create `.gitignore`:
```text
__pycache__/
*.py[cod]
.venv/
.pytest_cache/
dist/
build/
*.egg-info/
reports/
.superpowers/
```

Create `pyproject.toml`:
```toml
[build-system]
requires = ["hatchling>=1.25"]
build-backend = "hatchling.build"

[project]
name = "jp-deal-finder"
version = "0.1.0"
description = "Local CLI deal & hidden-junk finder for Mercari Japan"
requires-python = ">=3.11,<3.14"
dependencies = [
    "mercapi>=0.5.0",
    "rich>=13.9.0",
    "deep-translator>=1.11.4",
]

[project.optional-dependencies]
dev = [
    "pytest>=8.3.0",
    "pytest-asyncio>=0.24.0",
]

[project.scripts]
jp-deals = "jp_deal_finder.cli:main"

[tool.hatch.build.targets.wheel]
packages = ["src/jp_deal_finder"]

[tool.pytest.ini_options]
testpaths = ["tests"]
asyncio_mode = "auto"
```

Create `src/jp_deal_finder/__init__.py`:
```python
"""JP Deal Finder — Mercari Japan deal and hidden-junk finder CLI."""

__version__ = "0.1.0"
```

- [ ] **Step 2: Write the failing test `tests/test_models_and_links.py`**

```python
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
```

- [ ] **Step 3: Sync environment and run test to verify it fails**

Run: `uv sync --extra dev && uv run pytest tests/test_models_and_links.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'jp_deal_finder.links'` (or `models`).

- [ ] **Step 4: Implement `src/jp_deal_finder/models.py` and `src/jp_deal_finder/links.py`**

Create `src/jp_deal_finder/models.py`:
```python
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
```

Create `src/jp_deal_finder/links.py`:
```python
from __future__ import annotations

from jp_deal_finder.models import ItemLinks

ONEMALL_HOME = "https://onemall.jp"
SHOP_ITEM_TYPES = frozenset({"ITEM_TYPE_BEYOND", "SHOP", "MERCARI_SHOPS"})


def build_links(item_id: str, item_type: str = "ITEM_TYPE_MERCARI") -> ItemLinks:
    """Build outbound Mercari JP, Buyee, and OneMall URLs for a listing."""
    normalized_type = (item_type or "ITEM_TYPE_MERCARI").upper()
    is_shop = normalized_type in SHOP_ITEM_TYPES or "BEYOND" in normalized_type or "SHOP" in normalized_type

    if is_shop:
        return ItemLinks(
            mercari=f"https://jp.mercari.com/shops/product/{item_id}",
            buyee=None,
            onemall=ONEMALL_HOME,
        )

    return ItemLinks(
        mercari=f"https://jp.mercari.com/item/{item_id}",
        buyee=f"https://buyee.jp/mercari/item/{item_id}",
        onemall=ONEMALL_HOME,
    )
```

- [ ] **Step 5: Run tests to verify pass**

Run: `uv run pytest tests/test_models_and_links.py -v`
Expected: 5 passed.

- [ ] **Step 6: Commit**

```bash
git add .python-version .gitignore pyproject.toml uv.lock src/jp_deal_finder/__init__.py src/jp_deal_finder/models.py src/jp_deal_finder/links.py tests/test_models_and_links.py
git commit -m "feat: scaffold project, core models, and proxy link builders"
```

---

### Task 2: Keyword Expansion, Presets & Optional Translation

**Files:**
- Create: `src/jp_deal_finder/keywords.py`
- Test: `tests/test_keywords.py`

**Interfaces:**
- Consumes: none
- Produces:
  - `jp_deal_finder.keywords.EN_TO_JP_ALIASES: dict[str, str]`
  - `jp_deal_finder.keywords.PRESETS: dict[str, dict[str, object]]` (keys: `"junk-cameras"`, `"retro-handhelds"`, `"retro-consoles"`, `"walkman-audio"`; each has `"description": str`, `"junk_mode": bool`, `"queries": tuple[str, ...]`)
  - `jp_deal_finder.keywords.ResolvedQuery(original: str, jp_query: str, active_query: str, sold_query: str, matched_aliases: tuple[tuple[str, str], ...], used_translator: bool, warning: str | None)`
  - `jp_deal_finder.keywords.resolve_query(query: str, *, junk_mode: bool = False, translate: bool = False, translator: Callable[[str], str] | None = None) -> ResolvedQuery`
  - `jp_deal_finder.keywords.translate_text(text: str, translator: Callable[[str], str] | None = None) -> tuple[str, str | None]`

- [ ] **Step 1: Write the failing test `tests/test_keywords.py`**

```python
from jp_deal_finder.keywords import PRESETS, resolve_query, translate_text


def test_resolve_multiword_english_phrase_preserves_model_number():
    res = resolve_query("olympus xa2")
    assert res.jp_query == "オリンパス XA2"
    assert res.active_query == "オリンパス XA2"
    assert res.sold_query == "オリンパス XA2"
    assert ("olympus", "オリンパス") in res.matched_aliases


def test_resolve_longest_phrase_first():
    res = resolve_query("gameboy pocket")
    assert res.jp_query == "ゲームボーイポケット"
    assert res.matched_aliases == (("gameboy pocket", "ゲームボーイポケット"),)


def test_resolve_raw_japanese_passthrough():
    res = resolve_query("ゲームボーイカラー 本体")
    assert res.jp_query == "ゲームボーイカラー 本体"
    assert res.matched_aliases == ()


def test_resolve_junk_mode_appends_junk_only_to_active_query():
    res = resolve_query("gameboy advance sp", junk_mode=True)
    assert res.sold_query == "ゲームボーイアドバンスSP"
    assert res.active_query == "ゲームボーイアドバンスSP ジャンク"


def test_resolve_junk_mode_strips_junk_from_sold_query_when_user_included_it():
    res = resolve_query("オリンパス XA ジャンク", junk_mode=True)
    assert res.active_query == "オリンパス XA ジャンク"
    assert res.sold_query == "オリンパス XA"


def test_resolve_optional_translator_used_for_unmapped_english():
    def fake_translator(text: str) -> str:
        assert text == "vintage rangefinder"
        return "ヴィンテージ レンジファインダー"

    res = resolve_query("vintage rangefinder", translate=True, translator=fake_translator)
    assert res.jp_query == "ヴィンテージ レンジファインダー"
    assert res.used_translator is True
    assert res.warning is None


def test_resolve_translator_failure_falls_back_gracefully():
    def broken_translator(_text: str) -> str:
        raise RuntimeError("network offline")

    res = resolve_query("rare synth", translate=True, translator=broken_translator)
    assert res.jp_query == "rare synth"
    assert res.used_translator is False
    assert res.warning is not None and "offline" in res.warning


def test_translate_text_graceful_fallback():
    def broken(_text: str) -> str:
        raise ConnectionError("timeout")

    translated, warning = translate_text("動作未確認です", translator=broken)
    assert translated == "動作未確認です"
    assert warning is not None


def test_presets_have_expected_keys_and_nonempty_queries():
    assert {"junk-cameras", "retro-handhelds", "retro-consoles", "walkman-audio"} <= set(PRESETS)
    for name, preset in PRESETS.items():
        assert isinstance(preset["description"], str) and preset["description"]
        assert isinstance(preset["junk_mode"], bool)
        queries = preset["queries"]
        assert isinstance(queries, tuple) and len(queries) >= 3, name
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_keywords.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'jp_deal_finder.keywords'`.

- [ ] **Step 3: Implement `src/jp_deal_finder/keywords.py`**

```python
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

EN_TO_JP_ALIASES: dict[str, str] = {
    # Retro handhelds
    "gameboy advance sp": "ゲームボーイアドバンスSP",
    "game boy advance sp": "ゲームボーイアドバンスSP",
    "gameboy advance": "ゲームボーイアドバンス",
    "game boy advance": "ゲームボーイアドバンス",
    "gameboy pocket": "ゲームボーイポケット",
    "game boy pocket": "ゲームボーイポケット",
    "gameboy color": "ゲームボーイカラー",
    "game boy color": "ゲームボーイカラー",
    "gameboy micro": "ゲームボーイミクロ",
    "game boy micro": "ゲームボーイミクロ",
    "gameboy": "ゲームボーイ",
    "game boy": "ゲームボーイ",
    "nintendo 3ds": "ニンテンドー3DS",
    "new 3ds": "Newニンテンドー3DS",
    "3ds": "ニンテンドー3DS",
    "nintendo ds": "ニンテンドーDS",
    "wonderswan color": "ワンダースワンカラー",
    "wonderswan": "ワンダースワン",
    "neo geo pocket": "ネオジオポケット",
    "game gear": "ゲームギア",
    "ps vita": "PS Vita",
    "playstation vita": "PS Vita",
    "psp": "PSP",
    # Retro consoles
    "super famicom": "スーパーファミコン",
    "famicom": "ファミコン",
    "pc engine": "PCエンジン",
    "sega saturn": "セガサターン",
    "dreamcast": "ドリームキャスト",
    "mega drive": "メガドライブ",
    "nintendo 64": "ニンテンドー64",
    "gamecube": "ゲームキューブ",
    "game cube": "ゲームキューブ",
    "playstation 2": "プレステ2",
    "playstation": "プレイステーション",
    # Cameras & lenses
    "olympus pen": "オリンパス ペン",
    "olympus mju": "オリンパス ミュー",
    "olympus": "オリンパス",
    "pentax": "ペンタックス",
    "minolta": "ミノルタ",
    "konica": "コニカ",
    "yashica": "ヤシカ",
    "contax": "コンタックス",
    "ricoh": "リコー",
    "fujifilm": "富士フイルム",
    "nikon": "ニコン",
    "canon": "キヤノン",
    "leica": "ライカ",
    "mamiya": "マミヤ",
    "bronica": "ブロニカ",
    "cyber-shot": "サイバーショット",
    "cybershot": "サイバーショット",
    "coolpix": "クールピクス",
    "film camera": "フィルムカメラ",
    "digital camera": "デジカメ",
    "digicam": "デジカメ",
    "compact camera": "コンパクトカメラ",
    "lens": "レンズ",
    # Electronics & audio
    "sony walkman": "ソニー ウォークマン",
    "walkman": "ウォークマン",
    "md player": "MDプレーヤー",
    "minidisc": "MDプレーヤー",
    "discman": "ディスクマン",
    "cassette player": "カセットプレーヤー",
    "camcorder": "ビデオカメラ",
    "handycam": "ハンディカム",
    "synthesizer": "シンセサイザー",
    "turntable": "ターンテーブル",
    # Common modifiers
    "junk": "ジャンク",
    "untested": "動作未確認",
    "bundle": "まとめ売り",
    "console": "本体",
}

PRESETS: dict[str, dict[str, object]] = {
    "junk-cameras": {
        "description": "Untested & junk vintage film/digital compact cameras (Olympus, Pentax, Minolta, Konica, Canon IXY, Cyber-shot)",
        "junk_mode": True,
        "queries": (
            "オリンパス フィルムカメラ",
            "ペンタックス コンパクトカメラ",
            "ミノルタ フィルムカメラ",
            "コニカ フィルムカメラ",
            "キヤノン IXY デジカメ",
            "ソニー サイバーショット",
        ),
    },
    "retro-handhelds": {
        "description": "Game Boy series, WonderSwan, PSP, and Nintendo 3DS handheld deals",
        "junk_mode": True,
        "queries": (
            "ゲームボーイポケット 本体",
            "ゲームボーイカラー 本体",
            "ゲームボーイアドバンスSP 本体",
            "ワンダースワン 本体",
            "ニンテンドー3DS 本体",
            "PSP 本体",
        ),
    },
    "retro-consoles": {
        "description": "Japanese retro home consoles (Super Famicom, PC Engine, Saturn, Dreamcast, GameCube)",
        "junk_mode": False,
        "queries": (
            "スーパーファミコン 本体",
            "PCエンジン 本体",
            "セガサターン 本体",
            "ドリームキャスト 本体",
            "ゲームキューブ 本体",
        ),
    },
    "walkman-audio": {
        "description": "Vintage portable audio (Sony Walkman, MiniDisc players, Discman)",
        "junk_mode": True,
        "queries": (
            "ソニー ウォークマン カセット",
            "MDプレーヤー",
            "ソニー ディスクマン",
        ),
    },
}

_SORTED_ALIASES: tuple[tuple[str, str], ...] = tuple(
    sorted(EN_TO_JP_ALIASES.items(), key=lambda kv: len(kv[0]), reverse=True)
)
_HAS_JAPANESE_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff]")
_HAS_ASCII_WORD_RE = re.compile(r"[A-Za-z]{2,}")


@dataclass(frozen=True)
class ResolvedQuery:
    original: str
    jp_query: str
    active_query: str
    sold_query: str
    matched_aliases: tuple[tuple[str, str], ...]
    used_translator: bool
    warning: str | None


def _default_en_to_jp_translator(text: str) -> str:
    from deep_translator import GoogleTranslator

    return str(GoogleTranslator(source="auto", target="ja").translate(text))


def _default_jp_to_en_translator(text: str) -> str:
    from deep_translator import GoogleTranslator

    return str(GoogleTranslator(source="ja", target="en").translate(text))


def _normalize_spaces(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _uppercase_model_tokens(text: str) -> str:
    """Normalize leftover ASCII alphanumeric model tokens like xa2 -> XA2."""
    def _repl(match: re.Match[str]) -> str:
        token = match.group(0)
        if any(ch.isdigit() for ch in token) and token.islower():
            return token.upper()
        return token

    return re.sub(r"\b[a-zA-Z0-9-]+\b", _repl, text)


def resolve_query(
    query: str,
    *,
    junk_mode: bool = False,
    translate: bool = False,
    translator: Callable[[str], str] | None = None,
) -> ResolvedQuery:
    """Resolve user query into Japanese Mercari queries for active and sold searches."""
    cleaned = _normalize_spaces(query)
    working = cleaned
    matched: list[tuple[str, str]] = []

    for en_term, jp_term in _SORTED_ALIASES:
        pattern = re.compile(rf"(?<![A-Za-z0-9]){re.escape(en_term)}(?![A-Za-z0-9])", re.IGNORECASE)
        if pattern.search(working):
            working = pattern.sub(jp_term, working)
            matched.append((en_term, jp_term))

    working = _normalize_spaces(_uppercase_model_tokens(working))
    used_translator = False
    warning: str | None = None

    if translate and not matched and not _HAS_JAPANESE_RE.search(working) and _HAS_ASCII_WORD_RE.search(working):
        fn = translator or _default_en_to_jp_translator
        try:
            translated = _normalize_spaces(fn(working))
            if translated:
                working = translated
                used_translator = True
        except Exception as exc:  # noqa: BLE001
            warning = f"Translation unavailable ({exc}); using raw query."

    if junk_mode:
        sold_base = _normalize_spaces(working.replace("ジャンク", ""))
        sold_query = sold_base or working
        active_query = working if "ジャンク" in working else _normalize_spaces(f"{working} ジャンク")
    else:
        active_query = working
        sold_query = working

    return ResolvedQuery(
        original=cleaned,
        jp_query=working,
        active_query=active_query,
        sold_query=sold_query,
        matched_aliases=tuple(matched),
        used_translator=used_translator,
        warning=warning,
    )


def translate_text(
    text: str,
    translator: Callable[[str], str] | None = None,
) -> tuple[str, str | None]:
    """Translate Japanese text to English with graceful fallback on error."""
    if not text or not text.strip():
        return text, None
    fn = translator or _default_jp_to_en_translator
    try:
        translated = fn(text)
        return (translated or text), None
    except Exception as exc:  # noqa: BLE001
        return text, f"Translation unavailable ({exc}); showing original Japanese text."
```

- [ ] **Step 4: Run tests to verify pass**

Run: `uv run pytest tests/test_keywords.py -v`
Expected: 9 passed.

- [ ] **Step 5: Commit**

```bash
git add src/jp_deal_finder/keywords.py tests/test_keywords.py
git commit -m "feat: add EN-to-JP keyword resolver, presets, and translator fallback"
```

---

### Task 3: Deal Scoring, Decoy Filtering & Junk Classification

**Files:**
- Create: `src/jp_deal_finder/scoring.py`
- Test: `tests/test_scoring.py`

**Interfaces:**
- Consumes:
  - `jp_deal_finder.models.Listing`, `CompStats`, `JunkTier`, `ScoredListing`
  - `jp_deal_finder.links.build_links`
- Produces:
  - `jp_deal_finder.scoring.detect_decoy(title: str, description: str | None = None) -> tuple[bool, tuple[str, ...]]`
  - `jp_deal_finder.scoring.classify_junk(title: str, description: str | None = None) -> tuple[JunkTier, tuple[str, ...]]`
  - `jp_deal_finder.scoring.compute_comp_stats(query: str, sold_listings: list[Listing]) -> CompStats`
  - `jp_deal_finder.scoring.score_listings(active_listings: list[Listing], comp_stats: CompStats, *, junk_mode: bool = False, source_query: str = "", now: datetime | None = None) -> list[ScoredListing]`

- [ ] **Step 1: Write the failing test `tests/test_scoring.py`**

```python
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_scoring.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'jp_deal_finder.scoring'`.

- [ ] **Step 3: Implement `src/jp_deal_finder/scoring.py`**

```python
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
    fresh_cutoff = ref_now - timedelta(hours=24)
    scored: list[ScoredListing] = []

    for item in active_listings:
        is_decoy, decoy_reasons = detect_decoy(item.name, item.description)
        junk_tier, junk_signals = classify_junk(item.name, item.description)

        discount_pct: float | None = None
        if comp_stats.median_price and comp_stats.median_price > 0:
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

    scored.sort(key=lambda s: (-s.deal_score, s.listing.price))
    return scored
```

- [ ] **Step 4: Run tests to verify pass**

Run: `uv run pytest tests/test_scoring.py -v`
Expected: 7 passed.

- [ ] **Step 5: Commit**

```bash
git add src/jp_deal_finder/scoring.py tests/test_scoring.py
git commit -m "feat: implement decoy filtering, junk classification, and deal scoring"
```

---

### Task 4: SQLite Cache & Async Mercari JP Client

**Files:**
- Create: `src/jp_deal_finder/cache.py`
- Create: `src/jp_deal_finder/client.py`
- Test: `tests/test_cache.py`
- Test: `tests/test_client.py`

**Interfaces:**
- Consumes:
  - `jp_deal_finder.models.Listing`
- Produces:
  - `jp_deal_finder.cache.ACTIVE_TTL_SECONDS = 900` (15 minutes)
  - `jp_deal_finder.cache.SOLD_TTL_SECONDS = 21600` (6 hours)
  - `jp_deal_finder.cache.default_cache_path() -> Path`
  - `jp_deal_finder.cache.SearchCache(db_path: Path | None = None)` with:
    - `.make_key(jp_query: str, status: str, price_min: int | None, price_max: int | None, limit: int) -> str`
    - `.get(cache_key: str, ttl_seconds: int, now: float | None = None) -> list[Listing] | None`
    - `.set(cache_key: str, listings: list[Listing], now: float | None = None) -> None`
    - `.clear() -> int` (returns deleted row count)
  - `jp_deal_finder.client.MercariClientError(Exception)`
  - `jp_deal_finder.client.SearchPairResult(active: list[Listing], sold: list[Listing], active_from_cache: bool, sold_from_cache: bool)`
  - `jp_deal_finder.client.MercariClient(api: Any | None = None, cache: SearchCache | None = None, max_concurrency: int = 3, max_retries: int = 3, retry_base_delay: float = 0.5, item_delay_range: tuple[float, float] = (0.3, 0.6))` with:
    - `async def search(self, keyword: str, *, sold: bool = False, price_min: int | None = None, price_max: int | None = None, limit: int = 60, no_cache: bool = False) -> tuple[list[Listing], bool]`
    - `async def fetch_search_pair(self, active_keyword: str, sold_keyword: str, *, price_min: int | None = None, price_max: int | None = None, limit: int = 60, no_cache: bool = False) -> SearchPairResult`
    - `async def get_item(self, item_id: str) -> Listing | None`
    - `async def enrich_items(self, listings: list[Listing], count: int) -> list[Listing]`

- [ ] **Step 1: Verify installed `mercapi` signatures in `.venv` before coding `client.py`**

Run: `uv run python -c "import inspect, mercapi; from mercapi import Mercapi; from mercapi.requests import SearchRequestData; print(inspect.signature(Mercapi.search)); print([m for m in dir(SearchRequestData.Status) if not m.startswith('_')]); print([m for m in dir(SearchRequestData.SortBy) if not m.startswith('_')])"`
Note the exact parameter names and enum names so `client.py` matches the installed `mercapi` version verbatim.

- [ ] **Step 2: Write failing tests `tests/test_cache.py` and `tests/test_client.py`**

Create `tests/test_cache.py`:
```python
from datetime import datetime, timezone

from jp_deal_finder.cache import ACTIVE_TTL_SECONDS, SOLD_TTL_SECONDS, SearchCache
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
```

Create `tests/test_client.py`:
```python
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from jp_deal_finder.cache import SearchCache
from jp_deal_finder.client import MercariClient, MercariClientError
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
    def __init__(self, pages_by_call=None, item_responses=None, fail_times=0):
        self.pages_by_call = pages_by_call or {}
        self.item_responses = item_responses or {}
        self.fail_times = fail_times
        self.search_calls = []
        self.item_calls = []

    async def search(self, query, **kwargs):
        self.search_calls.append((query, kwargs))
        if self.fail_times > 0:
            self.fail_times -= 1
            raise RuntimeError("429 Too Many Requests")

        status = kwargs.get("status")
        is_sold = bool(status and any("SOLD" in str(s) for s in status))
        pages = self.pages_by_call.get((query, is_sold), [[]])

        def _make_page(idx: int):
            items = pages[idx] if idx < len(pages) else []

            async def _next_page():
                if idx + 1 >= len(pages):
                    return None
                return _make_page(idx + 1)

            return SimpleNamespace(items=items, next_page=_next_page)

        return _make_page(0)

    async def item(self, item_id):
        self.item_calls.append(item_id)
        resp = self.item_responses.get(item_id)
        if isinstance(resp, Exception):
            raise resp
        return resp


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
    assert enriched[1].description is None
```

- [ ] **Step 3: Run tests to verify they fail**

Run: `uv run pytest tests/test_cache.py tests/test_client.py -v`
Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 4: Implement `src/jp_deal_finder/cache.py` and `src/jp_deal_finder/client.py`**

Create `src/jp_deal_finder/cache.py`:
```python
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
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
        self.db_path = db_path or default_cache_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path)

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS search_cache (
                    cache_key TEXT PRIMARY KEY,
                    payload_json TEXT NOT NULL,
                    fetched_at REAL NOT NULL
                )
                """
            )
            conn.commit()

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
        with self._connect() as conn:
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
        with self._connect() as conn:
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
            conn.commit()

    def clear(self) -> int:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM search_cache")
            conn.commit()
            return int(cur.rowcount or 0)
```

Create `src/jp_deal_finder/client.py`:
```python
from __future__ import annotations

import asyncio
import random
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
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, tz=timezone.utc)
    if isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value)
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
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
    text = str(exc).lower()
    return "403" in text or "404" in text or "forbidden" in text or "not found" in text or "deleted" in text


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
        *,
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

    async def _call_with_retry(self, fn: Any, *args: Any, **kwargs: Any) -> Any:
        last_exc: Exception | None = None
        for attempt in range(self.max_retries):
            try:
                async with self._semaphore:
                    return await fn(*args, **kwargs)
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                if attempt + 1 >= self.max_retries:
                    break
                delay = self.retry_base_delay * (2**attempt)
                if delay > 0:
                    await asyncio.sleep(delay)
        raise MercariClientError(f"Mercari request failed after {self.max_retries} attempts: {last_exc}") from last_exc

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
            next_page_fn = getattr(page, "next_page", None)
            if not callable(next_page_fn):
                break
            page = await self._call_with_retry(next_page_fn)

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
        for attempt in range(self.max_retries):
            try:
                async with self._semaphore:
                    raw = await api.item(item_id)
                return _to_listing(raw) if raw is not None else None
            except Exception as exc:  # noqa: BLE001
                if _is_not_found_or_forbidden(exc):
                    return None
                if attempt + 1 >= self.max_retries:
                    raise MercariClientError(f"Failed fetching item {item_id}: {exc}") from exc
                delay = self.retry_base_delay * (2**attempt)
                if delay > 0:
                    await asyncio.sleep(delay)
        return None

    async def enrich_items(self, listings: list[Listing], count: int) -> list[Listing]:
        """Fetch full descriptions for the top `count` listings with polite pacing."""
        if count <= 0 or not listings:
            return list(listings)

        updated = list(listings)
        target_count = min(count, len(updated))
        lo, hi = self.item_delay_range

        for idx in range(target_count):
            if idx > 0 and hi > 0:
                await asyncio.sleep(random.uniform(lo, hi))
            full = await self.get_item(updated[idx].id)
            if full is not None:
                updated[idx] = Listing(
                    id=updated[idx].id,
                    name=full.name or updated[idx].name,
                    price=full.price or updated[idx].price,
                    status=full.status or updated[idx].status,
                    thumbnails=full.thumbnails or updated[idx].thumbnails,
                    created=full.created or updated[idx].created,
                    updated=full.updated or updated[idx].updated,
                    item_type=full.item_type or updated[idx].item_type,
                    seller_id=full.seller_id or updated[idx].seller_id,
                    description=full.description,
                    num_likes=full.num_likes,
                )
        return updated
```

*(Note for Task 4 implementer: verify exact `SearchRequestData` enum names from Step 1; if `mercapi` uses different kwarg names such as `sort_by` vs `sort` or `status`, update `_build_search_kwargs` to match the installed `mercapi` version and add a unit test exercising `_build_search_kwargs`!)*

- [ ] **Step 5: Run tests to verify pass**

Run: `uv run pytest tests/test_cache.py tests/test_client.py -v`
Expected: 7 passed.

- [ ] **Step 6: Commit**

```bash
git add src/jp_deal_finder/cache.py src/jp_deal_finder/client.py tests/test_cache.py tests/test_client.py
git commit -m "feat: add SQLite search cache and async Mercari JP client"
```

---

### Task 5: Rich Terminal Table, Self-Contained HTML Report & JSON/CSV Exporters

**Files:**
- Create: `src/jp_deal_finder/render.py`
- Test: `tests/test_render.py`

**Interfaces:**
- Consumes:
  - `jp_deal_finder.models.CompStats`, `JunkTier`, `ScoredListing`
- Produces:
  - `jp_deal_finder.render.default_report_path(slug_source: str, reports_dir: Path | None = None, now: datetime | None = None) -> Path`
  - `jp_deal_finder.render.render_terminal_table(scored: list[ScoredListing], comp_stats: CompStats | list[CompStats], *, title: str, jp_query: str = "", top: int = 25, cache_note: str = "", console: Console | None = None) -> None`
  - `jp_deal_finder.render.render_html_report(scored: list[ScoredListing], comp_stats: CompStats | list[CompStats], *, title: str, jp_query: str = "") -> str`
  - `jp_deal_finder.render.write_html_report(path: Path, html_content: str) -> Path`
  - `jp_deal_finder.render.export_json(path: Path, scored: list[ScoredListing], comp_stats: CompStats | list[CompStats]) -> Path`
  - `jp_deal_finder.render.export_csv(path: Path, scored: list[ScoredListing]) -> Path`

- [ ] **Step 1: Write the failing test `tests/test_render.py`**

```python
import csv
import json
from datetime import datetime, timezone
from io import StringIO

from rich.console import Console

from jp_deal_finder.links import build_links
from jp_deal_finder.models import CompStats, JunkTier, Listing, ScoredListing
from jp_deal_finder.render import (
    default_report_path,
    export_csv,
    export_json,
    render_html_report,
    render_terminal_table,
)


def _sample_scored(name: str = "オリンパス XA 動作未確認", item_id: str = "m123") -> ScoredListing:
    listing = Listing(
        id=item_id,
        name=name,
        price=4500,
        status="ITEM_STATUS_ON_SALE",
        thumbnails=("https://static.mercdn.net/thumb/m123_1.jpg",),
        created=datetime(2026, 12, 20, 4, 0, tzinfo=timezone.utc),
        updated=None,
        description="充電器なし <script>alert(1)</script>",
    )
    return ScoredListing(
        listing=listing,
        is_decoy=False,
        decoy_reasons=(),
        junk_tier=JunkTier.PROMISING_JUNK,
        junk_signals=("動作未確認",),
        discount_pct=55.0,
        deal_score=72.0,
        links=build_links(item_id),
        source_query="オリンパス XA",
    )


def _sample_stats(low_confidence: bool = False) -> CompStats:
    return CompStats(
        query="オリンパス XA",
        raw_count=12,
        clean_count=3 if low_confidence else 10,
        excluded_decoys=2,
        median_price=10000.0,
        q1_price=8500.0,
        q3_price=12000.0,
        min_price=7000,
        max_price=15000,
        low_confidence=low_confidence,
    )


def test_render_terminal_table_outputs_summary_and_rows():
    buf = StringIO()
    console = Console(file=buf, force_terminal=False, width=140)
    render_terminal_table(
        [_sample_scored()],
        _sample_stats(),
        title="olympus xa",
        jp_query="オリンパス XA",
        console=console,
    )
    out = buf.getvalue()
    assert "オリンパス XA" in out
    assert "4,500" in out
    assert "55.0%" in out or "-55%" in out


def test_render_terminal_table_warns_on_low_confidence():
    buf = StringIO()
    console = Console(file=buf, force_terminal=False, width=140)
    render_terminal_table([_sample_scored()], _sample_stats(low_confidence=True), title="rare", console=console)
    assert "low confidence" in buf.getvalue().lower()


def test_render_html_report_escapes_xss_and_includes_proxy_links():
    evil = _sample_scored(name='<b>Bad</b><script>alert("xss")</script>', item_id="m777")
    html_doc = render_html_report([evil], _sample_stats(), title='search "<script>"', jp_query="オリンパス XA")

    assert '<script>alert("xss")</script>' not in html_doc
    assert "<script>alert(1)</script>" not in html_doc
    assert "&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;" in html_doc
    assert "https://jp.mercari.com/item/m777" in html_doc
    assert "https://buyee.jp/mercari/item/m777" in html_doc
    assert "https://onemall.jp" in html_doc


def test_export_json_and_csv(tmp_path):
    items = [_sample_scored()]
    stats = _sample_stats()

    json_path = export_json(tmp_path / "out.json", items, stats)
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert payload["items"][0]["id"] == "m123"
    assert payload["items"][0]["buyee_url"] == "https://buyee.jp/mercari/item/m123"

    csv_path = export_csv(tmp_path / "out.csv", items)
    with csv_path.open(encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 1
    assert rows[0]["id"] == "m123"
    assert rows[0]["junk_tier"] == "promising_junk"


def test_default_report_path_sanitizes_slug(tmp_path):
    dt = datetime(2026, 12, 20, 16, 30, 0, tzinfo=timezone.utc)
    path = default_report_path("olympus xa / junk!", reports_dir=tmp_path, now=dt)
    assert path.parent == tmp_path
    assert path.name == "20261220-163000-olympus-xa-junk.html"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_render.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'jp_deal_finder.render'`.

- [ ] **Step 3: Implement `src/jp_deal_finder/render.py`**

```python
from __future__ import annotations

import csv
import html
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from jp_deal_finder.models import CompStats, JunkTier, ScoredListing


def _as_stats_list(comp_stats: CompStats | list[CompStats]) -> list[CompStats]:
    return comp_stats if isinstance(comp_stats, list) else [comp_stats]


def default_report_path(
    slug_source: str,
    reports_dir: Path | None = None,
    now: datetime | None = None,
) -> Path:
    ts = (now or datetime.now(timezone.utc)).strftime("%Y%m%d-%H%M%S")
    slug = re.sub(r"[^a-zA-Z0-9\u3040-\u30ff\u4e00-\u9fff]+", "-", slug_source.strip()).strip("-").lower()
    slug = slug[:48] or "search"
    target_dir = reports_dir or Path("reports")
    return target_dir / f"{ts}-{slug}.html"


def _fmt_yen(amount: float | int | None) -> str:
    if amount is None:
        return "—"
    return f"¥{int(round(amount)):,}"


def _fmt_discount(discount_pct: float | None, low_confidence: bool) -> str:
    if discount_pct is None or low_confidence:
        return "—"
    sign = "-" if discount_pct >= 0 else "+"
    return f"{sign}{abs(discount_pct):.1f}%"


def _junk_label(tier: JunkTier) -> tuple[str, str]:
    if tier is JunkTier.PROMISING_JUNK:
        return "PROMISING JUNK", "yellow"
    if tier is JunkTier.HARD_JUNK:
        return "HARD JUNK", "red"
    return "normal", "dim"


def render_terminal_table(
    scored: list[ScoredListing],
    comp_stats: CompStats | list[CompStats],
    *,
    title: str,
    jp_query: str = "",
    top: int = 25,
    cache_note: str = "",
    console: Console | None = None,
) -> None:
    out = console or Console()
    stats_list = _as_stats_list(comp_stats)
    stats_by_query = {s.query: s for s in stats_list}

    summary_lines: list[str] = []
    if jp_query and jp_query != title:
        summary_lines.append(f"[bold]Query:[/bold] {title}  →  [cyan]{jp_query}[/cyan]")
    else:
        summary_lines.append(f"[bold]Query:[/bold] [cyan]{jp_query or title}[/cyan]")

    if len(stats_list) == 1:
        s = stats_list[0]
        iqr_str = f"{_fmt_yen(s.q1_price)} – {_fmt_yen(s.q3_price)}" if s.q1_price and s.q3_price else "—"
        summary_lines.append(
            f"[bold]Sold Comps:[/bold] Median [green]{_fmt_yen(s.median_price)}[/green] "
            f"(IQR {iqr_str} | {s.clean_count} clean, {s.excluded_decoys} decoys excluded)"
        )
        if s.low_confidence:
            summary_lines.append("[bold yellow]⚠ Low confidence:[/bold yellow] fewer than 5 clean sold comps; discounts hidden.")
    else:
        low_count = sum(1 for s in stats_list if s.low_confidence)
        summary_lines.append(f"[bold]Multi-query hunt:[/bold] {len(stats_list)} queries ({low_count} low confidence)")

    if cache_note:
        summary_lines.append(f"[dim]{cache_note}[/dim]")

    out.print(Panel("\n".join(summary_lines), title="JP Deal Finder", border_style="blue"))

    if not scored:
        out.print("[yellow]No matching listings found.[/yellow]")
        return

    table = Table(show_header=True, header_style="bold cyan", expand=True)
    table.add_column("#", justify="right", width=3)
    table.add_column("Price", justify="right", width=10)
    table.add_column("vs Sold", justify="right", width=9)
    table.add_column("Tag", width=15)
    table.add_column("Title", ratio=3)
    table.add_column("ID / Mercari", width=16)

    for idx, item in enumerate(scored[:top], start=1):
        stats = stats_by_query.get(item.source_query) or stats_list[0]
        disc_str = _fmt_discount(item.discount_pct, stats.low_confidence)
        disc_style = "bold green" if (item.discount_pct or 0) >= 25 and not stats.low_confidence else "white"

        if item.is_decoy:
            tag_text, tag_style = "DECOY", "magenta"
        else:
            tag_text, tag_style = _junk_label(item.junk_tier)

        title_text = item.listing.name
        if item.junk_signals:
            title_text = f"{title_text} [dim]({', '.join(item.junk_signals[:2])})[/dim]"

        link_markup = f"[link={item.links.mercari}]{item.listing.id}[/link]"
        table.add_row(
            str(idx),
            _fmt_yen(item.listing.price),
            f"[{disc_style}]{disc_str}[/{disc_style}]",
            f"[{tag_style}]{tag_text}[/{tag_style}]",
            title_text,
            link_markup,
        )

    out.print(table)


def _scored_to_export_dict(item: ScoredListing, stats_by_query: dict[str, CompStats]) -> dict[str, Any]:
    stats = stats_by_query.get(item.source_query)
    return {
        "id": item.listing.id,
        "name": item.listing.name,
        "price_jpy": item.listing.price,
        "sold_median_jpy": stats.median_price if stats else None,
        "low_confidence": stats.low_confidence if stats else True,
        "discount_pct": item.discount_pct,
        "deal_score": item.deal_score,
        "junk_tier": item.junk_tier.value,
        "junk_signals": list(item.junk_signals),
        "is_decoy": item.is_decoy,
        "decoy_reasons": list(item.decoy_reasons),
        "source_query": item.source_query,
        "created": item.listing.created.isoformat() if item.listing.created else None,
        "thumbnail": item.listing.thumbnails[0] if item.listing.thumbnails else None,
        "description": item.listing.description,
        "mercari_url": item.links.mercari,
        "buyee_url": item.links.buyee,
        "onemall_url": item.links.onemall,
    }


def render_html_report(
    scored: list[ScoredListing],
    comp_stats: CompStats | list[CompStats],
    *,
    title: str,
    jp_query: str = "",
) -> str:
    stats_list = _as_stats_list(comp_stats)
    stats_by_query = {s.query: s for s in stats_list}

    safe_title = html.escape(title)
    safe_jp = html.escape(jp_query or title)

    summary_pills: list[str] = []
    for s in stats_list[:6]:
        warn = " ⚠ low comps" if s.low_confidence else ""
        summary_pills.append(
            f'<span class="pill"><strong>{html.escape(s.query)}</strong>: '
            f'median {html.escape(_fmt_yen(s.median_price))} '
            f'({s.clean_count} clean / {s.excluded_decoys} decoys{warn})</span>'
        )

    cards_html: list[str] = []
    for item in scored:
        stats = stats_by_query.get(item.source_query) or stats_list[0]
        disc_val = item.discount_pct if (item.discount_pct is not None and not stats.low_confidence) else -999.0
        disc_text = _fmt_discount(item.discount_pct, stats.low_confidence)
        thumb = html.escape(item.listing.thumbnails[0]) if item.listing.thumbnails else ""
        safe_name = html.escape(item.listing.name)
        safe_desc = html.escape((item.listing.description or "")[:240])
        safe_mercari = html.escape(item.links.mercari)
        safe_onemall = html.escape(item.links.onemall)
        safe_signals = html.escape(", ".join(item.junk_signals))
        safe_query = html.escape(item.source_query)

        badges: list[str] = []
        if item.discount_pct is not None and not stats.low_confidence and item.discount_pct > 0:
            badges.append(f'<span class="badge badge-deal">{html.escape(disc_text)} vs sold</span>')
        if item.junk_tier is JunkTier.PROMISING_JUNK:
            badges.append('<span class="badge badge-promising">Promising Junk</span>')
        elif item.junk_tier is JunkTier.HARD_JUNK:
            badges.append('<span class="badge badge-hard">Hard Junk</span>')
        if item.is_decoy:
            badges.append('<span class="badge badge-decoy">Decoy</span>')

        buyee_btn = (
            f'<a class="btn btn-buyee" href="{html.escape(item.links.buyee)}" target="_blank" rel="noopener">Buyee</a>'
            if item.links.buyee
            else ""
        )
        img_tag = f'<img src="{thumb}" alt="" loading="lazy">' if thumb else '<div class="no-img">No Image</div>'
        desc_block = f'<p class="desc">{safe_desc}</p>' if safe_desc else ""
        signals_block = f'<div class="signals">Signals: {safe_signals}</div>' if safe_signals else ""
        created_ts = int(item.listing.created.timestamp()) if item.listing.created else 0

        cards_html.append(
            f'<article class="card" '
            f'data-title="{safe_name.lower()}" '
            f'data-price="{item.listing.price}" '
            f'data-discount="{disc_val}" '
            f'data-score="{item.deal_score}" '
            f'data-created="{created_ts}" '
            f'data-junk="{item.junk_tier.value}" '
            f'data-decoy="{str(item.is_decoy).lower()}">'
            f'<div class="thumb-wrap">{img_tag}</div>'
            f'<div class="card-body">'
            f'<div class="badges">{"".join(badges)}</div>'
            f'<div class="price-row"><span class="price">{html.escape(_fmt_yen(item.listing.price))}</span>'
            f'<span class="comp">Sold med: {html.escape(_fmt_yen(stats.median_price))}</span></div>'
            f'<h3 class="title">{safe_name}</h3>'
            f'{signals_block}{desc_block}'
            f'<div class="meta">{safe_query} · {html.escape(item.listing.id)}</div>'
            f'<div class="actions">'
            f'<a class="btn btn-mercari" href="{safe_mercari}" target="_blank" rel="noopener">Mercari JP</a>'
            f'{buyee_btn}'
            f'<button class="btn btn-onemall" type="button" data-url="{safe_mercari}" data-onemall="{safe_onemall}">Copy + OneMall</button>'
            f'</div></div></article>'
        )

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>JP Deal Finder — {safe_title}</title>
<style>
  :root {{ --bg:#0f172a; --card:#1e293b; --muted:#94a3b8; --text:#f8fafc; --accent:#38bdf8; --green:#22c55e; --amber:#f59e0b; --red:#ef4444; --purple:#c084fc; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:system-ui,-apple-system,sans-serif; background:var(--bg); color:var(--text); padding:20px; }}
  header {{ max-width:1400px; margin:0 auto 18px; }}
  h1 {{ margin:0 0 6px; font-size:1.4rem; }}
  .sub {{ color:var(--muted); font-size:0.95rem; margin-bottom:10px; }}
  .pills {{ display:flex; flex-wrap:wrap; gap:8px; margin-bottom:14px; }}
  .pill {{ background:#1e293b; border:1px solid #334155; border-radius:999px; padding:4px 12px; font-size:0.85rem; }}
  .controls {{ max-width:1400px; margin:0 auto 18px; display:flex; flex-wrap:wrap; gap:10px; align-items:center; background:#1e293b; padding:12px; border-radius:10px; }}
  .controls input, .controls select {{ background:#0f172a; color:var(--text); border:1px solid #334155; border-radius:6px; padding:7px 10px; font-size:0.9rem; }}
  .chip {{ background:#0f172a; color:var(--text); border:1px solid #475569; border-radius:999px; padding:6px 12px; cursor:pointer; font-size:0.85rem; }}
  .chip.active {{ background:var(--accent); color:#0f172a; border-color:var(--accent); font-weight:600; }}
  .grid {{ max-width:1400px; margin:0 auto; display:grid; grid-template-columns:repeat(auto-fill,minmax(270px,1fr)); gap:16px; }}
  .card {{ background:var(--card); border:1px solid #334155; border-radius:12px; overflow:hidden; display:flex; flex-direction:column; }}
  .thumb-wrap {{ width:100%; aspect-ratio:1/1; background:#020617; overflow:hidden; }}
  .thumb-wrap img {{ width:100%; height:100%; object-fit:cover; display:block; }}
  .no-img {{ display:grid; place-items:center; height:100%; color:var(--muted); }}
  .card-body {{ padding:12px; display:flex; flex-direction:column; gap:7px; flex:1; }}
  .badges {{ display:flex; flex-wrap:wrap; gap:5px; min-height:22px; }}
  .badge {{ font-size:0.74rem; font-weight:700; padding:2px 8px; border-radius:999px; }}
  .badge-deal {{ background:rgba(34,197,94,.2); color:#86efac; }}
  .badge-promising {{ background:rgba(245,158,11,.22); color:#fcd34d; }}
  .badge-hard {{ background:rgba(239,68,68,.22); color:#fca5a5; }}
  .badge-decoy {{ background:rgba(192,132,252,.22); color:#e9d5ff; }}
  .price-row {{ display:flex; justify-content:space-between; align-items:baseline; }}
  .price {{ font-size:1.2rem; font-weight:700; }}
  .comp {{ font-size:0.8rem; color:var(--muted); }}
  .title {{ margin:0; font-size:0.95rem; line-height:1.35; font-weight:500; }}
  .signals {{ font-size:0.8rem; color:#fcd34d; }}
  .desc {{ margin:0; font-size:0.8rem; color:var(--muted); line-height:1.35; }}
  .meta {{ font-size:0.75rem; color:var(--muted); margin-top:auto; }}
  .actions {{ display:flex; gap:6px; flex-wrap:wrap; padding-top:6px; }}
  .btn {{ text-decoration:none; border:none; border-radius:6px; padding:6px 10px; font-size:0.8rem; font-weight:600; cursor:pointer; }}
  .btn-mercari {{ background:#ef4444; color:#fff; }}
  .btn-buyee {{ background:#2563eb; color:#fff; }}
  .btn-onemall {{ background:#0f766e; color:#fff; }}
  #toast {{ position:fixed; bottom:20px; right:20px; background:#22c55e; color:#052e16; font-weight:700; padding:10px 16px; border-radius:8px; display:none; }}
</style>
</head>
<body>
<header>
  <h1>JP Deal Finder: {safe_title}</h1>
  <div class="sub">Mercari JP Query: <strong>{safe_jp}</strong> · <span id="visible-count">{len(scored)}</span> shown</div>
  <div class="pills">{"".join(summary_pills)}</div>
</header>
<section class="controls">
  <input id="q" type="search" placeholder="Filter titles...">
  <input id="maxPrice" type="number" placeholder="Max ¥" min="0" step="500">
  <button class="chip active" data-mode="all">All</button>
  <button class="chip" data-mode="underpriced">Underpriced ≥20%</button>
  <button class="chip" data-mode="promising">Promising Junk</button>
  <label><input id="hideHard" type="checkbox"> Hide Hard Junk</label>
  <label><input id="showDecoys" type="checkbox"> Show Decoys</label>
  <select id="sort">
    <option value="score">Sort: Deal Score</option>
    <option value="discount">Sort: Discount %</option>
    <option value="price">Sort: Lowest Price</option>
    <option value="created">Sort: Newest</option>
  </select>
</section>
<main id="grid" class="grid">
  {"".join(cards_html)}
</main>
<div id="toast">Copied Mercari URL — paste into OneMall</div>
<script>
(() => {{
  const grid = document.getElementById('grid');
  const cards = Array.from(grid.querySelectorAll('.card'));
  const qEl = document.getElementById('q');
  const maxEl = document.getElementById('maxPrice');
  const hideHardEl = document.getElementById('hideHard');
  const showDecoysEl = document.getElementById('showDecoys');
  const sortEl = document.getElementById('sort');
  const countEl = document.getElementById('visible-count');
  const chips = Array.from(document.querySelectorAll('.chip'));
  let mode = 'all';

  function apply() {{
    const q = (qEl.value || '').trim().toLowerCase();
    const maxP = maxEl.value ? Number(maxEl.value) : Infinity;
    const hideHard = hideHardEl.checked;
    const showDecoys = showDecoysEl.checked;

    let visible = 0;
    for (const c of cards) {{
      const isDecoy = c.dataset.decoy === 'true';
      const junk = c.dataset.junk;
      const price = Number(c.dataset.price);
      const disc = Number(c.dataset.discount);
      const title = c.dataset.title || '';

      let ok = true;
      if (isDecoy && !showDecoys) ok = false;
      if (hideHard && junk === 'hard_junk') ok = false;
      if (price > maxP) ok = false;
      if (q && !title.includes(q)) ok = false;
      if (mode === 'underpriced' && disc < 20) ok = false;
      if (mode === 'promising' && junk !== 'promising_junk') ok = false;

      c.style.display = ok ? '' : 'none';
      if (ok) visible++;
    }}

    const sortKey = sortEl.value;
    cards.sort((a, b) => {{
      if (sortKey === 'price') return Number(a.dataset.price) - Number(b.dataset.price);
      if (sortKey === 'discount') return Number(b.dataset.discount) - Number(a.dataset.discount);
      if (sortKey === 'created') return Number(b.dataset.created) - Number(a.dataset.created);
      return Number(b.dataset.score) - Number(a.dataset.score);
    }});
    for (const c of cards) grid.appendChild(c);
    countEl.textContent = String(visible);
  }}

  chips.forEach(btn => btn.addEventListener('click', () => {{
    chips.forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
    mode = btn.dataset.mode;
    apply();
  }}));
  [qEl, maxEl, hideHardEl, showDecoysEl, sortEl].forEach(el => el.addEventListener('input', apply));
  [hideHardEl, showDecoysEl, sortEl].forEach(el => el.addEventListener('change', apply));

  const toast = document.getElementById('toast');
  grid.addEventListener('click', async (ev) => {{
    const btn = ev.target.closest('.btn-onemall');
    if (!btn) return;
    const mercariUrl = btn.dataset.url;
    const onemallUrl = btn.dataset.onemall;
    try {{ await navigator.clipboard.writeText(mercariUrl); }} catch (_) {{}}
    toast.style.display = 'block';
    setTimeout(() => {{ toast.style.display = 'none'; }}, 2400);
    window.open(onemallUrl, '_blank', 'noopener');
  }});
  apply();
}})();
</script>
</body>
</html>
"""


def write_html_report(path: Path, html_content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(html_content, encoding="utf-8")
    return path


def export_json(
    path: Path,
    scored: list[ScoredListing],
    comp_stats: CompStats | list[CompStats],
) -> Path:
    stats_list = _as_stats_list(comp_stats)
    stats_by_query = {s.query: s for s in stats_list}
    payload = {
        "comp_stats": [
            {
                "query": s.query,
                "raw_count": s.raw_count,
                "clean_count": s.clean_count,
                "excluded_decoys": s.excluded_decoys,
                "median_price": s.median_price,
                "q1_price": s.q1_price,
                "q3_price": s.q3_price,
                "min_price": s.min_price,
                "max_price": s.max_price,
                "low_confidence": s.low_confidence,
            }
            for s in stats_list
        ],
        "items": [_scored_to_export_dict(item, stats_by_query) for item in scored],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def export_csv(path: Path, scored: list[ScoredListing]) -> Path:
    fieldnames = [
        "id",
        "name",
        "price_jpy",
        "discount_pct",
        "deal_score",
        "junk_tier",
        "junk_signals",
        "is_decoy",
        "source_query",
        "mercari_url",
        "buyee_url",
        "onemall_url",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for item in scored:
            writer.writerow(
                {
                    "id": item.listing.id,
                    "name": item.listing.name,
                    "price_jpy": item.listing.price,
                    "discount_pct": item.discount_pct,
                    "deal_score": item.deal_score,
                    "junk_tier": item.junk_tier.value,
                    "junk_signals": "|".join(item.junk_signals),
                    "is_decoy": item.is_decoy,
                    "source_query": item.source_query,
                    "mercari_url": item.links.mercari,
                    "buyee_url": item.links.buyee or "",
                    "onemall_url": item.links.onemall,
                }
            )
    return path
```

- [ ] **Step 4: Run tests to verify pass**

Run: `uv run pytest tests/test_render.py -v`
Expected: 5 passed.

- [ ] **Step 5: Commit**

```bash
git add src/jp_deal_finder/render.py tests/test_render.py
git commit -m "feat: add rich terminal table, self-contained HTML report, and JSON/CSV exporters"
```

---

### Task 6: CLI Entry Point, End-to-End Integration & README

**Files:**
- Create: `src/jp_deal_finder/cli.py`
- Create: `README.md`
- Test: `tests/test_cli.py`

**Interfaces:**
- Consumes:
  - `jp_deal_finder.cache.SearchCache`
  - `jp_deal_finder.client.MercariClient`, `MercariClientError`
  - `jp_deal_finder.keywords.PRESETS`, `resolve_query`, `translate_text`
  - `jp_deal_finder.links.build_links`
  - `jp_deal_finder.models.JunkTier`
  - `jp_deal_finder.render.default_report_path`, `export_csv`, `export_json`, `render_html_report`, `render_terminal_table`, `write_html_report`
  - `jp_deal_finder.scoring.classify_junk`, `compute_comp_stats`, `detect_decoy`, `score_listings`
- Produces:
  - `jp_deal_finder.cli.build_parser() -> argparse.ArgumentParser`
  - `jp_deal_finder.cli.run_cli(argv: list[str] | None = None, *, client_factory: Callable[[SearchCache], MercariClient] | None = None, console: Console | None = None) -> int`
  - `jp_deal_finder.cli.main() -> None`

- [ ] **Step 1: Write the failing test `tests/test_cli.py`**

```python
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path

from rich.console import Console

from jp_deal_finder.cache import SearchCache
from jp_deal_finder.cli import run_cli
from jp_deal_finder.client import SearchPairResult
from jp_deal_finder.models import Listing


def _item(item_id: str, name: str, price: int, *, status: str = "ITEM_STATUS_ON_SALE", description: str | None = None) -> Listing:
    return Listing(
        id=item_id,
        name=name,
        price=price,
        status=status,
        thumbnails=("https://example.com/1.jpg",),
        created=datetime(2026, 12, 20, 4, 0, tzinfo=timezone.utc),
        updated=None,
        description=description,
    )


class FakeClient:
    def __init__(self, cache: SearchCache) -> None:
        self.cache = cache
        self.pair_calls: list[tuple[str, str]] = []
        self.enriched_counts: list[int] = []

    async def fetch_search_pair(self, active_keyword, sold_keyword, **kwargs):
        self.pair_calls.append((active_keyword, sold_keyword))
        active = [
            _item("m_good", f"{active_keyword} 動作未確認", 4000),
            _item("m_decoy", f"{active_keyword} 空箱", 1000),
            _item("m_hard", f"{active_keyword} 液晶割れ", 3000),
        ]
        sold = [_item(f"s{i}", sold_keyword, 10000, status="ITEM_STATUS_SOLD_OUT") for i in range(6)]
        return SearchPairResult(active=active, sold=sold, active_from_cache=False, sold_from_cache=False)

    async def enrich_items(self, listings, count):
        self.enriched_counts.append(count)
        return listings

    async def get_item(self, item_id):
        if item_id == "m_missing":
            return None
        return _item(item_id, "オリンパス XA", 5500, description="通電確認のみ 充電器なし")


def test_cli_search_generates_html_and_filters_decoys(tmp_path):
    buf = StringIO()
    console = Console(file=buf, force_terminal=False, width=140)
    html_out = tmp_path / "report.html"
    json_out = tmp_path / "out.json"
    fake_holder: list[FakeClient] = []

    def factory(cache: SearchCache):
        c = FakeClient(cache)
        fake_holder.append(c)
        return c

    code = run_cli(
        [
            "search",
            "olympus xa",
            "--junk",
            "--hide-hard-junk",
            "--html",
            str(html_out),
            "--json",
            str(json_out),
            "--cache-path",
            str(tmp_path / "cache.db"),
        ],
        client_factory=factory,
        console=console,
    )
    assert code == 0
    assert fake_holder[0].pair_calls == [("オリンパス XA ジャンク", "オリンパス XA")]
    assert html_out.exists()
    assert json_out.exists()
    out = buf.getvalue()
    assert "m_good" in out
    assert "m_decoy" not in out
    assert "m_hard" not in out


def test_cli_hunt_preset_and_presets_list(tmp_path):
    buf = StringIO()
    console = Console(file=buf, force_terminal=False, width=140)

    assert run_cli(["presets"], console=console) == 0
    assert "junk-cameras" in buf.getvalue()

    html_out = tmp_path / "hunt.html"
    code = run_cli(
        [
            "hunt",
            "--preset",
            "walkman-audio",
            "--html",
            str(html_out),
            "--cache-path",
            str(tmp_path / "cache.db"),
        ],
        client_factory=FakeClient,
        console=console,
    )
    assert code == 0
    assert html_out.exists()


def test_cli_inspect_existing_and_missing(tmp_path):
    buf = StringIO()
    console = Console(file=buf, force_terminal=False, width=140)

    code_ok = run_cli(
        ["inspect", "m12345", "--cache-path", str(tmp_path / "cache.db")],
        client_factory=FakeClient,
        console=console,
    )
    assert code_ok == 0
    assert "https://buyee.jp/mercari/item/m12345" in buf.getvalue()

    code_missing = run_cli(
        ["inspect", "m_missing", "--cache-path", str(tmp_path / "cache.db")],
        client_factory=FakeClient,
        console=console,
    )
    assert code_missing == 1


def test_cli_cache_clear(tmp_path):
    buf = StringIO()
    console = Console(file=buf, force_terminal=False, width=140)
    db_path = tmp_path / "cache.db"
    cache = SearchCache(db_path)
    cache.set("k1", [_item("m1", "Test", 1000)])

    code = run_cli(["cache-clear", "--cache-path", str(db_path)], console=console)
    assert code == 0
    assert "1" in buf.getvalue()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_cli.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'jp_deal_finder.cli'`.

- [ ] **Step 3: Implement `src/jp_deal_finder/cli.py` and `README.md`**

Create `src/jp_deal_finder/cli.py`:
```python
from __future__ import annotations

import argparse
import asyncio
import sys
import webbrowser
from collections.abc import Callable
from pathlib import Path

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from jp_deal_finder.cache import SearchCache
from jp_deal_finder.client import MercariClient, MercariClientError
from jp_deal_finder.keywords import PRESETS, resolve_query, translate_text
from jp_deal_finder.links import build_links
from jp_deal_finder.models import CompStats, JunkTier, ScoredListing
from jp_deal_finder.render import (
    default_report_path,
    export_csv,
    export_json,
    render_html_report,
    render_terminal_table,
    write_html_report,
)
from jp_deal_finder.scoring import classify_junk, compute_comp_stats, detect_decoy, score_listings


def _add_common_cache_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--cache-path", type=Path, default=None, help="Override SQLite cache database path")
    parser.add_argument("--no-cache", action="store_true", help="Bypass cached results and fetch fresh data")


def _add_filter_and_output_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--max-price", type=int, default=None, help="Maximum price in JPY")
    parser.add_argument("--min-price", type=int, default=None, help="Minimum price in JPY")
    parser.add_argument("--min-discount", type=float, default=None, help="Minimum discount %% vs sold median")
    parser.add_argument("--limit", type=int, default=60, help="Max listings to fetch per search (default: 60)")
    parser.add_argument("--top", type=int, default=25, help="Rows to show in terminal table (default: 25)")
    parser.add_argument("--deep", type=int, default=0, help="Fetch full descriptions for top N listings")
    parser.add_argument("--show-decoys", action="store_true", help="Include decoy listings in terminal output")
    parser.add_argument("--hide-hard-junk", action="store_true", help="Hide hard-junk listings from output")
    parser.add_argument("--html", type=Path, default=None, help="Write self-contained HTML report to path")
    parser.add_argument("--no-html", action="store_true", help="Disable automatic HTML report generation")
    parser.add_argument("--open", dest="open_browser", action="store_true", help="Open generated HTML report in browser")
    parser.add_argument("--json", dest="json_path", type=Path, default=None, help="Export results to JSON file")
    parser.add_argument("--csv", dest="csv_path", type=Path, default=None, help="Export results to CSV file")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="jp-deals", description="Mercari Japan deal & hidden-junk finder")
    sub = parser.add_subparsers(dest="command", required=True)

    p_search = sub.add_parser("search", help="Search Mercari JP and rank deals against sold comps")
    p_search.add_argument("query", help="English or Japanese search query")
    p_search.add_argument("-j", "--junk", action="store_true", help="Hunt junk/untested units against normal sold comps")
    p_search.add_argument("--translate", action="store_true", help="Auto-translate unmapped English terms to Japanese")
    _add_filter_and_output_args(p_search)
    _add_common_cache_args(p_search)

    p_hunt = sub.add_parser("hunt", help="Run a bundled multi-query preset sweep")
    p_hunt.add_argument("--preset", required=True, choices=sorted(PRESETS.keys()), help="Preset name")
    _add_filter_and_output_args(p_hunt)
    _add_common_cache_args(p_hunt)

    p_inspect = sub.add_parser("inspect", help="Inspect full details for a Mercari item ID")
    p_inspect.add_argument("item_id", help="Mercari listing ID (e.g. m90925725213)")
    p_inspect.add_argument("--translate", action="store_true", help="Translate Japanese description to English")
    _add_common_cache_args(p_inspect)

    sub.add_parser("presets", help="List available hunt presets")

    p_clear = sub.add_parser("cache-clear", help="Clear the local SQLite cache")
    p_clear.add_argument("--cache-path", type=Path, default=None, help="Override SQLite cache database path")

    return parser


def _filter_scored(
    scored: list[ScoredListing],
    *,
    show_decoys: bool,
    hide_hard_junk: bool,
    min_discount: float | None,
    min_price: int | None,
    max_price: int | None,
) -> list[ScoredListing]:
    out: list[ScoredListing] = []
    for item in scored:
        if item.is_decoy and not show_decoys:
            continue
        if hide_hard_junk and item.junk_tier is JunkTier.HARD_JUNK:
            continue
        if min_price is not None and item.listing.price < min_price:
            continue
        if max_price is not None and item.listing.price > max_price:
            continue
        if min_discount is not None and (item.discount_pct is None or item.discount_pct < min_discount):
            continue
        out.append(item)
    return out


def _emit_outputs(
    *,
    terminal_items: list[ScoredListing],
    report_items: list[ScoredListing],
    comp_stats: CompStats | list[CompStats],
    title: str,
    jp_query: str,
    args: argparse.Namespace,
    cache_note: str,
    console: Console,
) -> None:
    render_terminal_table(
        terminal_items,
        comp_stats,
        title=title,
        jp_query=jp_query,
        top=args.top,
        cache_note=cache_note,
        console=console,
    )

    if not args.no_html:
        html_path = args.html or default_report_path(title)
        html_doc = render_html_report(report_items, comp_stats, title=title, jp_query=jp_query)
        written = write_html_report(html_path, html_doc)
        console.print(f"[green]HTML report saved:[/green] {written.resolve()}")
        if args.open_browser:
            webbrowser.open(written.resolve().as_uri())

    if args.json_path is not None:
        written_json = export_json(args.json_path, terminal_items, comp_stats)
        console.print(f"[green]JSON exported:[/green] {written_json.resolve()}")

    if args.csv_path is not None:
        written_csv = export_csv(args.csv_path, terminal_items)
        console.print(f"[green]CSV exported:[/green] {written_csv.resolve()}")


async def _handle_search(args: argparse.Namespace, client: MercariClient, console: Console) -> int:
    resolved = resolve_query(args.query, junk_mode=args.junk, translate=args.translate)
    if resolved.warning:
        console.print(f"[yellow]{resolved.warning}[/yellow]")

    pair = await client.fetch_search_pair(
        resolved.active_query,
        resolved.sold_query,
        price_min=args.min_price,
        price_max=args.max_price,
        limit=args.limit,
        no_cache=args.no_cache,
    )

    comp_stats = compute_comp_stats(resolved.sold_query, pair.sold)
    initial_scored = score_listings(pair.active, comp_stats, junk_mode=args.junk, source_query=resolved.sold_query)

    if args.deep > 0:
        non_decoys = [s.listing for s in initial_scored if not s.is_decoy]
        enriched = await client.enrich_items(non_decoys, args.deep)
        enriched_by_id = {item.id: item for item in enriched}
        merged_active = [enriched_by_id.get(item.id, item) for item in pair.active]
        initial_scored = score_listings(merged_active, comp_stats, junk_mode=args.junk, source_query=resolved.sold_query)

    filtered_terminal = _filter_scored(
        initial_scored,
        show_decoys=args.show_decoys,
        hide_hard_junk=args.hide_hard_junk,
        min_discount=args.min_discount,
        min_price=args.min_price,
        max_price=args.max_price,
    )
    # Keep decoys in HTML payload so the client-side "Show Decoys" toggle works.
    filtered_report = _filter_scored(
        initial_scored,
        show_decoys=True,
        hide_hard_junk=args.hide_hard_junk,
        min_discount=args.min_discount,
        min_price=args.min_price,
        max_price=args.max_price,
    )

    cache_note = (
        f"Active: {'cached' if pair.active_from_cache else 'live'} · "
        f"Sold comps: {'cached' if pair.sold_from_cache else 'live'}"
    )
    _emit_outputs(
        terminal_items=filtered_terminal,
        report_items=filtered_report,
        comp_stats=comp_stats,
        title=args.query,
        jp_query=resolved.active_query,
        args=args,
        cache_note=cache_note,
        console=console,
    )
    return 0


async def _handle_hunt(args: argparse.Namespace, client: MercariClient, console: Console) -> int:
    preset = PRESETS[args.preset]
    junk_mode = bool(preset["junk_mode"])
    queries: tuple[str, ...] = preset["queries"]  # type: ignore[assignment]

    all_stats: list[CompStats] = []
    all_scored: list[ScoredListing] = []
    seen_ids: set[str] = set()
    cached_hits = 0

    for raw_q in queries:
        resolved = resolve_query(raw_q, junk_mode=junk_mode)
        pair = await client.fetch_search_pair(
            resolved.active_query,
            resolved.sold_query,
            price_min=args.min_price,
            price_max=args.max_price,
            limit=args.limit,
            no_cache=args.no_cache,
        )
        if pair.active_from_cache:
            cached_hits += 1
        stats = compute_comp_stats(resolved.sold_query, pair.sold)
        all_stats.append(stats)
        scored = score_listings(pair.active, stats, junk_mode=junk_mode, source_query=resolved.sold_query)
        for s in scored:
            if s.listing.id not in seen_ids:
                seen_ids.add(s.listing.id)
                all_scored.append(s)

    all_scored.sort(key=lambda s: (-s.deal_score, s.listing.price))

    if args.deep > 0:
        candidates = [s.listing for s in all_scored if not s.is_decoy]
        enriched = await client.enrich_items(candidates, args.deep)
        enriched_by_id = {item.id: item for item in enriched}
        stats_by_q = {st.query: st for st in all_stats}
        rescored: list[ScoredListing] = []
        for s in all_scored:
            updated_listing = enriched_by_id.get(s.listing.id, s.listing)
            st = stats_by_q[s.source_query]
            rescored.extend(score_listings([updated_listing], st, junk_mode=junk_mode, source_query=s.source_query))
        all_scored = sorted(rescored, key=lambda s: (-s.deal_score, s.listing.price))

    filtered_terminal = _filter_scored(
        all_scored,
        show_decoys=args.show_decoys,
        hide_hard_junk=args.hide_hard_junk,
        min_discount=args.min_discount,
        min_price=args.min_price,
        max_price=args.max_price,
    )
    filtered_report = _filter_scored(
        all_scored,
        show_decoys=True,
        hide_hard_junk=args.hide_hard_junk,
        min_discount=args.min_discount,
        min_price=args.min_price,
        max_price=args.max_price,
    )

    _emit_outputs(
        terminal_items=filtered_terminal,
        report_items=filtered_report,
        comp_stats=all_stats,
        title=f"preset:{args.preset}",
        jp_query=", ".join(queries),
        args=args,
        cache_note=f"Preset '{args.preset}': {len(queries)} queries ({cached_hits} cached active)",
        console=console,
    )
    return 0


async def _handle_inspect(args: argparse.Namespace, client: MercariClient, console: Console) -> int:
    item = await client.get_item(args.item_id)
    if item is None:
        console.print(f"[red]Listing {args.item_id} not found or deleted (403/404).[/red]")
        return 1

    is_decoy, decoy_reasons = detect_decoy(item.name, item.description)
    junk_tier, junk_signals = classify_junk(item.name, item.description)
    links = build_links(item.id, item.item_type)

    desc_display = item.description or "(no description)"
    if args.translate and item.description:
        translated, warning = translate_text(item.description)
        if warning:
            console.print(f"[yellow]{warning}[/yellow]")
        else:
            desc_display = f"{translated}\n\n[dim]Original JP:[/dim]\n{item.description}"

    lines = [
        f"[bold]Title:[/bold] {item.name}",
        f"[bold]Price:[/bold] ¥{item.price:,}  |  [bold]Status:[/bold] {item.status}  |  [bold]Likes:[/bold] {item.num_likes if item.num_likes is not None else '—'}",
        f"[bold]Junk Tier:[/bold] {junk_tier.value} ({', '.join(junk_signals) or 'none'})",
        f"[bold]Decoy:[/bold] {'yes (' + ', '.join(decoy_reasons) + ')' if is_decoy else 'no'}",
        f"[bold]Mercari JP:[/bold] {links.mercari}",
        f"[bold]Buyee:[/bold] {links.buyee or 'N/A (Mercari Shops)'}",
        f"[bold]OneMall:[/bold] {links.onemall} (paste Mercari URL)",
        "",
        f"[bold]Description:[/bold]\n{desc_display}",
    ]
    console.print(Panel("\n".join(lines), title=f"Inspect {item.id}", border_style="cyan"))
    return 0


def _handle_presets(console: Console) -> int:
    table = Table(title="Available Hunt Presets", header_style="bold cyan")
    table.add_column("Preset", style="bold green")
    table.add_column("Mode", width=10)
    table.add_column("Description")
    table.add_column("JP Queries")
    for name, cfg in PRESETS.items():
        queries: tuple[str, ...] = cfg["queries"]  # type: ignore[assignment]
        mode = "junk" if cfg["junk_mode"] else "normal"
        table.add_row(name, mode, str(cfg["description"]), ", ".join(queries))
    console.print(table)
    return 0


def run_cli(
    argv: list[str] | None = None,
    *,
    client_factory: Callable[[SearchCache], MercariClient] | None = None,
    console: Console | None = None,
) -> int:
    out = console or Console()
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "presets":
        return _handle_presets(out)

    cache = SearchCache(args.cache_path)
    if args.command == "cache-clear":
        removed = cache.clear()
        out.print(f"[green]Cleared {removed} cached entries from {cache.db_path}.[/green]")
        return 0

    client = client_factory(cache) if client_factory is not None else MercariClient(cache=cache)
    try:
        if args.command == "search":
            return asyncio.run(_handle_search(args, client, out))
        if args.command == "hunt":
            return asyncio.run(_handle_hunt(args, client, out))
        if args.command == "inspect":
            return asyncio.run(_handle_inspect(args, client, out))
    except MercariClientError as exc:
        out.print(f"[bold red]Error:[/bold red] {exc}")
        return 1
    return 0


def main() -> None:
    sys.exit(run_cli())
```

Create `README.md`:
```markdown
# JP Deal Finder (`jp-deals`)

Local Python CLI for finding underpriced listings and promising untested/junk bargains for retro games, cameras, and electronics on **Mercari Japan**, with direct outbound links to **Mercari JP**, **Buyee**, and **OneMall.jp**.

## Setup

```bash
uv sync --extra dev
```

## Usage

```bash
# Search with English or Japanese keywords (outputs rich table + HTML photo report)
uv run jp-deals search "olympus xa" --open

# Junk/untested hunt priced against clean normal sold comps
uv run jp-deals search "gameboy pocket" --junk --max-price 8000 --min-discount 25 --deep 10 --open

# Run a multi-query preset sweep
uv run jp-deals presets
uv run jp-deals hunt --preset junk-cameras --hide-hard-junk --open

# Inspect a single listing's description (with optional JP -> EN translation)
uv run jp-deals inspect m90925725213 --translate

# Clear local SQLite cache
uv run jp-deals cache-clear
```

## Tests

```bash
uv run pytest -v
```
```

- [ ] **Step 4: Run full test suite**

Run: `uv run pytest -v`
Expected: All tests across all test files PASS.

- [ ] **Step 5: Verify CLI entry point help works**

Run: `uv run jp-deals --help && uv run jp-deals presets`
Expected: Help and presets table render cleanly with exit code 0.

- [ ] **Step 6: Commit**

```bash
git add src/jp_deal_finder/cli.py tests/test_cli.py README.md
git commit -m "feat: add jp-deals CLI entry point, hunt/inspect commands, and README"
```
