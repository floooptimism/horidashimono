import json
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path

import pytest
from rich.console import Console

import jp_deal_finder.fx as fx_mod
from jp_deal_finder.cache import SearchCache
from jp_deal_finder.cli import run_cli
from jp_deal_finder.client import MercariClientError, SearchPairResult
from jp_deal_finder.models import Listing


@pytest.fixture(autouse=True)
def _stub_fx_rates(monkeypatch):
    monkeypatch.delenv("JP_DEAL_FINDER_CURRENCY", raising=False)
    monkeypatch.setattr(fx_mod, "fetch_jpy_rates", lambda timeout=5.0: {"PHP": 0.38, "USD": 0.0067, "EUR": 0.0061})


def _item(
    item_id: str,
    name: str,
    price: int,
    *,
    status: str = "ITEM_STATUS_ON_SALE",
    description: str | None = None,
) -> Listing:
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
        if item_id == "m_brackets":
            return _item(
                item_id,
                "[美品] オリンパス XA [/bold]",
                5500,
                status="[ON_SALE]",
                description="[訳あり] 通電確認のみ [red]充電器なし[/red]",
            )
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
    assert fake_holder[0].pair_calls == [("オリンパス xa ジャンク", "オリンパス xa")]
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


def test_cli_inspect_escapes_bracketed_markup(tmp_path, monkeypatch):
    buf = StringIO()
    console = Console(file=buf, force_terminal=False, width=140)

    monkeypatch.setattr(
        "jp_deal_finder.cli.translate_text",
        lambda _text: ("[translated] Power tested only [red]no charger[/red]", None),
    )

    code = run_cli(
        ["inspect", "m_brackets", "--translate", "--cache-path", str(tmp_path / "cache.db")],
        client_factory=FakeClient,
        console=console,
    )
    assert code == 0
    out = buf.getvalue()
    assert "[美品]" in out
    assert "[/bold]" in out
    assert "[訳あり]" in out
    assert "[red]" in out
    assert "[translated]" in out
    assert "[ON_SALE]" in out


def test_cli_cache_clear(tmp_path):
    buf = StringIO()
    console = Console(file=buf, force_terminal=False, width=140)
    db_path = tmp_path / "cache.db"
    cache = SearchCache(db_path)
    cache.set("k1", [_item("m1", "Test", 1000)])

    code = run_cli(["cache-clear", "--cache-path", str(db_path)], console=console)
    assert code == 0
    assert "1" in buf.getvalue()


def test_cli_search_deep_enriches_and_rescores(tmp_path):
    buf = StringIO()
    console = Console(file=buf, force_terminal=False, width=140)
    json_out = tmp_path / "deep_search.json"

    class DeepSearchClient:
        def __init__(self, cache: SearchCache) -> None:
            self.cache = cache
            self.enriched_calls: list[tuple[list[str], int]] = []

        async def fetch_search_pair(self, active_keyword, sold_keyword, **kwargs):
            active = [
                _item("m_hidden_hard", f"{sold_keyword} 本体", 4000),
                _item("m_hidden_promising", f"{sold_keyword} 本体B", 4000),
                _item("m_normal", f"{sold_keyword} 本体C", 4000),
                _item("m_decoy", f"{sold_keyword} 空箱", 1000),
            ]
            sold = [_item(f"s{i}", sold_keyword, 10000, status="ITEM_STATUS_SOLD_OUT") for i in range(6)]
            return SearchPairResult(active=active, sold=sold, active_from_cache=False, sold_from_cache=False)

        async def enrich_items(self, listings, count):
            self.enriched_calls.append(([item.id for item in listings], count))
            updated = []
            for item in listings[:count]:
                if item.id == "m_hidden_hard":
                    updated.append(_item(item.id, item.name, item.price, description="液晶割れ 部品取り"))
                elif item.id == "m_hidden_promising":
                    updated.append(_item(item.id, item.name, item.price, description="動作未確認 充電器なし"))
                else:
                    updated.append(item)
            return updated

    clients: list[DeepSearchClient] = []

    def factory(cache: SearchCache):
        c = DeepSearchClient(cache)
        clients.append(c)
        return c

    code = run_cli(
        [
            "search",
            "olympus xa",
            "--junk",
            "--deep",
            "2",
            "--hide-hard-junk",
            "--no-html",
            "--json",
            str(json_out),
            "--cache-path",
            str(tmp_path / "cache.db"),
        ],
        client_factory=factory,
        console=console,
    )
    assert code == 0
    assert clients[0].enriched_calls == [(["m_hidden_hard", "m_hidden_promising", "m_normal"], 2)]
    payload = json.loads(json_out.read_text(encoding="utf-8"))
    ids = [item["id"] for item in payload["items"]]
    assert ids == ["m_hidden_promising", "m_normal"]
    assert payload["items"][0]["junk_tier"] == "promising_junk"
    assert payload["items"][1]["junk_tier"] == "normal"
    assert payload["items"][0]["deal_score"] == payload["items"][1]["deal_score"] + 12.0


def test_cli_hunt_deep_enriches_and_rescores(tmp_path):
    buf = StringIO()
    console = Console(file=buf, force_terminal=False, width=140)
    json_out = tmp_path / "deep_hunt.json"

    class DeepHuntClient:
        def __init__(self, cache: SearchCache) -> None:
            self.cache = cache
            self.enriched_calls: list[tuple[list[str], int]] = []

        async def fetch_search_pair(self, active_keyword, sold_keyword, **kwargs):
            slug = sold_keyword.replace(" ", "_")
            active = [
                _item(f"h_hard_{slug}", f"{active_keyword} 本体", 4000),
                _item(f"h_prom_{slug}", f"{active_keyword} 本体2", 4000),
            ]
            sold = [_item(f"s_{slug}_{i}", sold_keyword, 10000, status="ITEM_STATUS_SOLD_OUT") for i in range(6)]
            return SearchPairResult(active=active, sold=sold, active_from_cache=False, sold_from_cache=False)

        async def enrich_items(self, listings, count):
            self.enriched_calls.append(([item.id for item in listings], count))
            out = []
            for idx, item in enumerate(listings[:count]):
                desc = "液晶割れ" if idx == 0 else "動作未確認"
                out.append(_item(item.id, item.name, item.price, description=desc))
            return out

    clients: list[DeepHuntClient] = []

    def factory(cache: SearchCache):
        c = DeepHuntClient(cache)
        clients.append(c)
        return c

    code = run_cli(
        [
            "hunt",
            "--preset",
            "walkman-audio",
            "--deep",
            "2",
            "--no-html",
            "--json",
            str(json_out),
            "--cache-path",
            str(tmp_path / "cache.db"),
        ],
        client_factory=factory,
        console=console,
    )
    assert code == 0
    assert len(clients[0].enriched_calls) == 1
    assert clients[0].enriched_calls[0][1] == 2
    payload = json.loads(json_out.read_text(encoding="utf-8"))
    by_id = {item["id"]: item for item in payload["items"]}
    enriched_first_id, enriched_second_id = clients[0].enriched_calls[0][0][:2]
    assert by_id[enriched_first_id]["junk_tier"] == "hard_junk"
    assert by_id[enriched_second_id]["junk_tier"] == "promising_junk"
    assert payload["items"][0]["id"] == enriched_second_id
    assert payload["items"][-1]["id"] == enriched_first_id


def test_cli_mercari_client_error_prints_error_and_exits_1(tmp_path):
    buf = StringIO()
    console = Console(file=buf, force_terminal=False, width=140)

    class FailingClient:
        def __init__(self, cache: SearchCache) -> None:
            self.cache = cache

        async def fetch_search_pair(self, active_keyword, sold_keyword, **kwargs):
            raise MercariClientError("Mercari API error [503]")

        async def get_item(self, item_id):
            raise MercariClientError("Inspect failed [500]")

    code_search = run_cli(
        ["search", "olympus xa", "--no-html", "--cache-path", str(tmp_path / "cache.db")],
        client_factory=FailingClient,
        console=console,
    )
    assert code_search == 1
    assert "Error:" in buf.getvalue()
    assert "Mercari API error [503]" in buf.getvalue()

    buf_inspect = StringIO()
    console_inspect = Console(file=buf_inspect, force_terminal=False, width=140)
    code_inspect = run_cli(
        ["inspect", "m12345", "--cache-path", str(tmp_path / "cache.db")],
        client_factory=FailingClient,
        console=console_inspect,
    )
    assert code_inspect == 1
    assert "Error:" in buf_inspect.getvalue()
    assert "Inspect failed [500]" in buf_inspect.getvalue()


def test_cli_default_php_currency_and_overrides(tmp_path):
    buf_php = StringIO()
    console_php = Console(file=buf_php, force_terminal=False, width=140)
    html_out = tmp_path / "php.html"

    code = run_cli(
        [
            "search",
            "olympus xa",
            "--html",
            str(html_out),
            "--cache-path",
            str(tmp_path / "cache.db"),
        ],
        client_factory=FakeClient,
        console=console_php,
    )
    assert code == 0
    assert "₱1,520" in buf_php.getvalue()
    assert "₱1,520" in html_out.read_text(encoding="utf-8")

    # Override to USD with manual FX rate
    buf_usd = StringIO()
    console_usd = Console(file=buf_usd, force_terminal=False, width=140)
    code_usd = run_cli(
        [
            "inspect",
            "m12345",
            "--currency",
            "USD",
            "--fx-rate",
            "0.01",
            "--cache-path",
            str(tmp_path / "cache.db"),
        ],
        client_factory=FakeClient,
        console=console_usd,
    )
    assert code_usd == 0
    assert "$55.00" in buf_usd.getvalue()

    # Override to JPY only
    buf_jpy = StringIO()
    console_jpy = Console(file=buf_jpy, force_terminal=False, width=140)
    code_jpy = run_cli(
        [
            "inspect",
            "m12345",
            "--currency",
            "JPY",
            "--cache-path",
            str(tmp_path / "cache.db"),
        ],
        client_factory=FakeClient,
        console=console_jpy,
    )
    assert code_jpy == 0
    assert "₱" not in buf_jpy.getvalue()
    assert "¥5,500" in buf_jpy.getvalue()


def test_cli_exclude_filters_sold_comps_and_active_in_search_and_hunt(tmp_path):
    class ExcludeClient:
        def __init__(self, cache: SearchCache) -> None:
            self.cache = cache

        async def fetch_search_pair(self, active_keyword, sold_keyword, **kwargs):
            active = [
                _item("a_keep", f"{active_keyword} E-M5 Mark III", 40000),
                _item("a_drop_em10", f"{active_keyword} E-M10 Mark III", 20000),
                _item("a_drop_x", f"{active_keyword} xマウント レンズ", 15000),
                _item("a_drop_lh", f"{active_keyword} LH-55B", 2000),
            ]
            sold = [
                _item(f"s_keep_{i}", f"{sold_keyword} E-M5 Mark III", 50000, status="ITEM_STATUS_SOLD_OUT")
                for i in range(5)
            ] + [
                _item(f"s_bad_{i}", f"{sold_keyword} e-m10 LH-55B", 5000, status="ITEM_STATUS_SOLD_OUT")
                for i in range(5)
            ]
            return SearchPairResult(active=active, sold=sold, active_from_cache=False, sold_from_cache=False)

        async def enrich_items(self, listings, count):
            return listings

    buf = StringIO()
    console = Console(file=buf, force_terminal=False, width=140)
    json_out = tmp_path / "exclude_search.json"
    code = run_cli(
        [
            "search",
            "olympus em5",
            "--exclude",
            "E-M10,Xマウント",
            "--exclude",
            "lh-55b",
            "--no-html",
            "--json",
            str(json_out),
            "--cache-path",
            str(tmp_path / "cache.db"),
        ],
        client_factory=ExcludeClient,
        console=console,
    )
    assert code == 0
    payload = json.loads(json_out.read_text(encoding="utf-8"))
    assert payload["comp_stats"][0]["clean_count"] == 5
    assert payload["comp_stats"][0]["median_price"] == 50000.0
    assert [it["id"] for it in payload["items"]] == ["a_keep"]
    assert payload["items"][0]["discount_pct"] == 20.0
    assert "Excluded: E-M10, Xマウント, lh-55b" in buf.getvalue()

    # Hunt command also accepts --exclude and applies it before comp stats
    json_hunt = tmp_path / "exclude_hunt.json"
    code_hunt = run_cli(
        [
            "hunt",
            "--preset",
            "walkman-audio",
            "--exclude",
            "E-M10,Xマウント,LH-55B",
            "--no-html",
            "--json",
            str(json_hunt),
            "--cache-path",
            str(tmp_path / "cache2.db"),
        ],
        client_factory=ExcludeClient,
        console=Console(file=StringIO(), force_terminal=False, width=140),
    )
    assert code_hunt == 0
    hunt_payload = json.loads(json_hunt.read_text(encoding="utf-8"))
    assert all(cs["median_price"] == 50000.0 for cs in hunt_payload["comp_stats"])
    assert all("E-M10" not in it["name"] for it in hunt_payload["items"])


def test_cli_inspect_shows_shutter_flaws_and_ph_vat(tmp_path):
    class RichInspectClient:
        def __init__(self, cache: SearchCache) -> None:
            self.cache = cache

        async def get_item(self, item_id):
            return _item(
                item_id,
                "OLYMPUS OM-D E-M1 Mark III",
                74000,
                description="シャッター回数は30772回です。ファインダーにコーティング劣化あり。注意事項\n保証対象外\n・落下、水没",
            )

    buf = StringIO()
    console = Console(file=buf, force_terminal=False, width=140)
    code = run_cli(
        ["inspect", "m_rich", "--currency", "PHP", "--fx-rate", "0.40", "--cache-path", str(tmp_path / "cache.db")],
        client_factory=RichInspectClient,
        console=console,
    )
    assert code == 0
    out = buf.getvalue()
    assert "normal" in out
    assert "30,772" in out
    assert "コーティング劣化" in out
    assert "+12% VAT" in out
    assert "₱3,552" in out
    assert "₱33,152" in out
