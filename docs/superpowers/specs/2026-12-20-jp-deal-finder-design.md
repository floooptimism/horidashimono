# JP Deal Finder — Design Spec

**Date:** 2026-12-20
**Project Path:** `/home/chris/Code/projects/jp-deal-finder`
**Target Platform:** Mercari Japan (`mercari.jp`) via `mercapi`, with outbound proxy links to Mercari JP, Buyee, and OneMall.jp
**Target Categories:** Retro games, electronics, and cameras
**Python Version:** 3.11–3.13 (pinned to `3.12` via `uv` to guarantee binary wheel compatibility for `mercapi` and its crypto dependencies)

---

## 1. Purpose & Success Criteria

Build a local Python CLI tool (`jp-deals`) that helps uncover underpriced listings and overlooked "untested / junk" bargains for retro games, cameras, and electronics on Mercari Japan.

Success criteria:
1. A user can run a single CLI command with either English (`"olympus xa"`, `"gameboy pocket"`) or Japanese (`"ゲームボーイ ポケット"`) queries and immediately see a ranked terminal table (`rich`) plus a self-contained, filterable local HTML photo report.
2. Sold-price baselines exclude non-hardware decoys (empty boxes, manuals, cables, cases) and extreme outliers before calculating deal discounts.
3. Listings are classified into `normal`, `promising_junk` (untested, power-on confirmed, missing charger/battery), and `hard_junk` (cracked screen, water damage, parts-only, heavy lens fungus).
4. Repeat filter tweaks and preset sweeps reuse a local SQLite cache to stay fast and avoid triggering Mercari rate limits.
5. Every listing provides direct links to Mercari JP (`jp.mercari.com/item/{id}`), Buyee (`buyee.jp/mercari/item/{id}`), and OneMall.jp (with one-click Mercari URL copy for pasting into OneMall's order bar).

---

## 2. Architecture & Module Boundaries

```text
jp-deal-finder/
├── pyproject.toml                  # Dependencies, package metadata, `jp-deals` console script
├── .python-version                 # 3.12
├── docs/superpowers/specs/         # Design specifications
├── src/jp_deal_finder/
│   ├── __init__.py
│   ├── models.py                   # Pure dataclasses/enums (Listing, CompStats, ScoredListing, JunkTier, SearchQuery)
│   ├── keywords.py                 # Curated EN→JP alias dictionary, presets, optional auto-translate fallback
│   ├── links.py                    # Outbound URL builders (Mercari JP, Buyee, OneMall)
│   ├── scoring.py                  # Pure decoy filter, junk-tier classifier, IQR sold-comp baseline, deal scorer
│   ├── cache.py                    # SQLite cache for sold comps & search snapshots (with TTLs)
│   ├── client.py                   # Async Mercari JP wrapper around `mercapi` with pacing, concurrency cap, retries
│   ├── render.py                   # Rich terminal table + self-contained HTML report + JSON/CSV exporters
│   └── cli.py                      # CLI entry point (`search`, `hunt`, `inspect`, `presets`, `cache-clear`)
└── tests/
    ├── test_models.py
    ├── test_keywords.py
    ├── test_links.py
    ├── test_scoring.py
    ├── test_cache.py
    ├── test_client.py
    ├── test_render.py
    └── test_cli.py
```

### Module Responsibilities & Interfaces

* **`models.py`**: Defines immutable/typed dataclasses with zero external network dependencies:
  * `JunkTier(Enum)`: `NORMAL`, `PROMISING_JUNK`, `HARD_JUNK`
  * `Listing`: `id`, `name`, `price`, `status`, `thumbnails`, `created`, `updated`, `item_type`, `seller_id`, `description` (optional, populated by `--deep` or `inspect`), `num_likes` (optional)
  * `CompStats`: `query`, `raw_count`, `clean_count`, `excluded_decoys`, `median_price`, `q1_price`, `q3_price`, `min_price`, `max_price`, `low_confidence` (`clean_count < 5`)
  * `ScoredListing`: wraps `Listing`, `is_decoy`, `decoy_reasons`, `junk_tier`, `junk_signals`, `discount_pct`, `deal_score`, `links`
* **`keywords.py`**:
  * Curated dictionary mapping common English retro game, camera, and electronics terms to Japanese Mercari search terms (e.g., `gameboy pocket` → `ゲームボーイポケット`, `olympus xa` → `オリンパス XA`, `famicom` → `ファミコン`, `super famicom` → `スーパーファミコン`, `pc engine` → `PCエンジン`, `walkman` → `ウォークマン`, `pentax` → `ペンタックス`, `minolta` → `ミノルタ`, `contax` → `コンタックス`, `cyber-shot` → `サイバーショット`, `md player` → `MDプレーヤー`, `gamecube` → `ゲームキューブ`, `dreamcast` → `ドリームキャスト`, `ps vita` → `PS Vita`, `3ds` → `ニンテンドー3DS`).
  * Phrase-first longest-match replacement so multi-word terms resolve cleanly while preserving model numbers (`XA2`, `SP`, `35Ti`, `SP-404`, etc.).
  * Optional `--translate` flag using `deep-translator` (Google Translate free backend) for unmapped English words; degrades gracefully to original text if offline or rate-limited.
  * Built-in hunt presets (`PRESETS` dict):
    * `junk-cameras`: compact film & digicam junk hunts (Olympus, Pentax, Minolta, Konica, Yashica, Canon IXY, Sony Cyber-shot)
    * `retro-handhelds`: Game Boy / Pocket / Color / Advance / SP, WonderSwan, Neo Geo Pocket, PSP, Vita, DS/3DS
    * `retro-consoles`: Famicom, Super Famicom, PC Engine, Saturn, Dreamcast, N64, GameCube
    * `walkman-audio`: Sony Walkman, MiniDisc (MD) players, Discman, cassette players
* **`links.py`**:
  * Given `item_id` and `item_type` (`ITEM_TYPE_MERCARI` vs `ITEM_TYPE_BEYOND` / shops):
    * Mercari JP: `https://jp.mercari.com/item/{item_id}` (or `https://jp.mercari.com/shops/product/{item_id}` for shop listings)
    * Buyee: `https://buyee.jp/mercari/item/{item_id}` (standard Mercari listings; `None` if Mercari Shops where Buyee uses a different route)
    * OneMall: `https://onemall.jp` (paired with the exact Mercari JP URL in HTML data attributes for one-click copy-and-open)
* **`scoring.py`**: Pure functions taking `list[Listing]` and returning `CompStats` and `list[ScoredListing]`.
  * **Decoy Detection:** Matches title (and description if present) against non-hardware decoy patterns:
    * Boxes/packaging: `空箱`, `箱のみ`, `外箱のみ`, `化粧箱のみ`
    * Manuals/paper: `説明書のみ`, `取説のみ`, `マニュアルのみ`, `カタログ`
    * Accessories/parts: `ケーブルのみ`, `充電器のみ`, `アダプターのみ`, `リモコンのみ`, `ケースのみ`, `ポーチのみ`, `ストラップのみ`, `蓋のみ`, `フタのみ`, `電池蓋`, `カバーのみ`, `保護フィルム`, `液晶フィルム`, `互換`
    * Exception guard: if the title explicitly says `本体` (main unit / console / camera body) or `セット` (bundle/set) alongside accessory words like `充電器`, do **not** treat accessory-only phrasing as a decoy unless an explicit `のみ` ("only") pattern matches.
  * **Junk / Untested Classification:**
    * Hard junk patterns (`HARD_JUNK`): `液晶割れ`, `画面割れ`, `液漏れ`, `水没`, `部品取り`, `パーツ取り`, `起動不可`, `電源入らず`, `通電不可`, `不動`, `破損`, `割れて`, `ジャンク完全`, `カビ多数`, `バルサム切れ`, `シャッター切れず`.
    * Promising junk patterns (`PROMISING_JUNK`): `動作未確認`, `通電確認`, `通電OK`, `通電のみ`, `充電器なし`, `充電器欠品`, `バッテリーなし`, `電池なし`, `現状品`, `未チェック`, `動作チェックなし`, or bare `ジャンク` when no hard-junk pattern is present.
    * Hard junk takes precedence over promising junk if both appear (e.g., `"動作未確認 液晶割れ ジャンク"` → `HARD_JUNK`).
  * **Sold-Comp Baseline (`compute_comp_stats`):**
    * Filter out decoys (`is_decoy == True`) and zero/invalid prices.
    * Apply IQR outlier trimming (`[Q1 - 1.5*IQR, Q3 + 1.5*IQR]`) when `len(prices) >= 8` so extreme mispriced lots or collector-sealed anomalies don't skew the baseline.
    * Compute `median_price`, `q1_price`, `q3_price`, `min_price`, `max_price`, and set `low_confidence = clean_count < 5`.
  * **Deal Scoring (`score_listings`):**
    * `discount_pct = ((median_price - price) / median_price) * 100` (clamped or `None` if `median_price == 0`).
    * Composite `deal_score` for sorting:
      * Base = `discount_pct` (when `not low_confidence`, else `0.0` so low-confidence searches sort cleanly by price/tier without inventing fake discounts).
      * Junk mode (`junk_mode=True`): `+12` bonus for `PROMISING_JUNK`, `-25` penalty for `HARD_JUNK`.
      * Normal mode (`junk_mode=False`): `+5` bonus for `PROMISING_JUNK` if discounted ≥ 25%, `-30` penalty for `HARD_JUNK`.
      * Freshness/overlooked nudge: `+5` if listed within the last 24 hours (when `created` timestamp is available).
* **`cache.py`**:
  * SQLite database at `~/.cache/jp-deal-finder/cache.db` (overrideable via `JP_DEAL_FINDER_CACHE` env var or `--cache-path`).
  * Table `search_cache(cache_key TEXT PRIMARY KEY, payload_json TEXT, fetched_at REAL)`, where `cache_key` is a SHA-256 hash of the normalized request tuple `(jp_query, status, price_min, price_max, limit)`.
  * Default TTLs: **6 hours** for `STATUS_SOLD_OUT` comps, **15 minutes** for `STATUS_ON_SALE` active listings. `--no-cache` bypasses reads and overwrites the cache entry with fresh results.
* **`client.py`**:
  * Wraps `mercapi.Mercapi` behind an async interface (`MercariClient`) so tests can inject a fake/mocked client cleanly.
  * Uses `asyncio.Semaphore(3)` to cap concurrent HTTP requests.
  * Pagination support up to a configurable limit (default 60 active items + 60 sold comps per search, roughly 1–2 API pages).
  * Exponential backoff retry (up to 3 attempts) on HTTP 429 / 5xx / transient network errors; converts 403 / deleted item errors in `get_item()` into `None` rather than crashing the batch.
  * Polite jittered delay (0.3–0.6s) between sequential `--deep` item detail fetches.
* **`render.py`**:
  * **Terminal (`rich`):** Summary header (Original query → JP query, sold median ¥, Q1–Q3 range, comp count, cache status) + ranked table (Rank, Price ¥, vs. Median %, Junk Tag, Title, Item ID + clickable terminal link).
  * **Self-Contained HTML Report:** Written to `reports/<YYYYMMDD-HHMMSS>-<slug>.html` (configurable via `--html <path>`). Includes:
    * Embedded CSS + vanilla JS (zero external CDN dependencies so it works completely offline except for loading Mercari thumbnail images).
    * Top summary banner with sold-comp stats (median, IQR range, clean vs decoy counts).
    * Instant client-side filter bar: text filter, max JPY slider/input, toggle chips (`All`, `Underpriced ≥20%`, `Promising Junk`, `Hide Hard Junk`, `Show Decoys`), and sort dropdown (`Deal Score`, `Discount %`, `Lowest Price`, `Newest`).
    * Responsive photo cards showing thumbnail, JPY price, discount badge, junk-tier badge + matched Japanese keywords, listing title, optional fetched description snippet, and action buttons: **Mercari JP**, **Buyee**, and **Copy URL + Open OneMall** (copies Mercari URL to clipboard with toast confirmation and opens `https://onemall.jp`).
  * **Exporters:** `--json <path>` and `--csv <path>` write structured scored results.

---

## 3. CLI Interface

Installed as `jp-deals` via `pyproject.toml` (`[project.scripts]`):

1. `jp-deals search <query>`
   * `--junk` / `-j`: Appends `ジャンク` to the **active** Mercari query (unless already present) while keeping the **sold-comp** query clean (without `ジャンク`) so junk units are priced against normal market value; also activates junk-mode scoring (`+12` boost for `promising_junk`, `-25` penalty for `hard_junk`).
   * `--max-price <int>` / `--min-price <int>`: Price bounds in JPY.
   * `--min-discount <float>`: Only show listings at least N% below sold median.
   * `--limit <int>`: Max listings fetched per side (default `60`).
   * `--top <int>`: Number of rows displayed in terminal table (default `25`; HTML report includes all matched items).
   * `--deep <int>`: Fetch full item descriptions for top N candidates and re-run decoy + junk classification using title + description (default `0`).
   * `--translate`: Auto-translate unmapped English terms via `deep-translator`.
   * `--show-decoys` / `--hide-hard-junk`: Visibility flags.
   * `--html <path>` / `--no-html` / `--open`: Save HTML report (default on, saved under `./reports/`) and optionally open in default browser.
   * `--json <path>` / `--csv <path>`: Export results.
   * `--no-cache`: Force live fetch from Mercari JP.
2. `jp-deals hunt --preset <name>` (e.g., `junk-cameras`, `retro-handhelds`, `retro-consoles`, `walkman-audio`)
   * Runs each query in the preset (with concurrency cap), computes per-query sold-comp baselines, merges the top-scoring deals into a unified ranked table + HTML report.
   * Supports `--max-price`, `--min-discount`, `--deep`, `--open`, `--no-cache`.
3. `jp-deals inspect <item_id>`
   * Fetches full item details for a single Mercari ID (e.g., `m123456789`), runs decoy/junk analysis on title + description, optionally translates description (`--translate`), and prints details + Mercari/Buyee/OneMall links.
4. `jp-deals presets`
   * Lists available hunt presets and their Japanese query terms.
5. `jp-deals cache-clear`
   * Clears the local SQLite cache.

---

## 4. Error Handling & Edge Cases

* **No sold comps or `< 5` clean sold comps:** Marks `CompStats.low_confidence = True`, displays a clear warning banner in both terminal and HTML report, and falls back to price + junk-tier sorting instead of displaying misleading discount percentages.
* **Deleted / 403 items during `--deep` or `inspect`:** Logged as a soft warning and skipped gracefully without aborting the rest of the run.
* **Rate limits / network failures:** Retries with exponential backoff; if Mercari still fails, prints an actionable error message and exits non-zero cleanly (no raw stack traces).
* **Translation unavailable:** If `deep-translator` fails or isn't reachable, falls back to the local curated dictionary + raw query with a notice.
* **HTML escaping:** All titles, descriptions, and query strings are strictly HTML-escaped (`html.escape`) when generating reports so untrusted listing text cannot inject HTML/JS.

---

## 5. Testing Strategy

All unit tests run offline with `pytest` (no live network requests):
* **`test_keywords.py`**: Multi-word EN→JP resolution, preserving model numbers, raw Japanese passthrough, preset integrity, graceful fallback when translator raises an error.
* **`test_links.py`**: Standard Mercari item URLs, Mercari Shops URLs, Buyee deep links, OneMall fallback.
* **`test_scoring.py`**: Decoy detection (`空箱`, `説明書のみ`, `ケースのみ`, `本体+充電器セット` non-decoy guard), junk classification (`promising_junk`, `hard_junk`, hard-over-promising precedence), IQR trimming, `< 5` comps `low_confidence`, discount & composite score ranking in normal vs junk mode.
* **`test_cache.py`**: Cache hit/miss, separate TTL expiration for active vs sold queries, `--no-cache` overwrite, `cache-clear`.
* **`test_client.py`**: Mocked `mercapi` client verifying concurrent active/sold fetch, retry on transient error, graceful `None` on 403/deleted item, semaphore limiting.
* **`test_render.py`**: Rich table renders cleanly without crashing on missing comps/thumbnails; HTML report escapes XSS payloads (`<script>` in title), includes Mercari/Buyee/OneMall links and badges; JSON/CSV export schemas.
* **`test_cli.py`**: End-to-end CLI invocation against mocked client verifying `search`, `hunt`, `inspect`, `presets`, and `cache-clear`.
