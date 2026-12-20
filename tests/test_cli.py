from datetime import datetime, timezone
from io import StringIO
from pathlib import Path

from rich.console import Console

from jp_deal_finder.cache import SearchCache
from jp_deal_finder.cli import run_cli
from jp_deal_finder.client import SearchPairResult
from jp_deal_finder.models import Listing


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
