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
