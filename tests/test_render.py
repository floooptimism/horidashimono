import csv
import json
from datetime import datetime, timezone
from io import StringIO

from rich.console import Console

from jp_deal_finder.links import build_links
from jp_deal_finder.models import CompStats, ItemLinks, JunkTier, Listing, ScoredListing
from jp_deal_finder.render import (
    default_report_path,
    export_csv,
    export_json,
    render_html_report,
    render_terminal_table,
    write_html_report,
)


def _sample_scored(
    name: str = "オリンパス XA 動作未確認",
    item_id: str = "m123",
    *,
    junk_tier: JunkTier = JunkTier.PROMISING_JUNK,
    junk_signals: tuple[str, ...] = ("動作未確認",),
    is_decoy: bool = False,
    discount_pct: float | None = 55.0,
    source_query: str = "オリンパス XA",
    links: ItemLinks | None = None,
) -> ScoredListing:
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
        is_decoy=is_decoy,
        decoy_reasons=("parts only",) if is_decoy else (),
        junk_tier=junk_tier,
        junk_signals=junk_signals,
        discount_pct=discount_pct,
        deal_score=72.0,
        links=links or build_links(item_id),
        source_query=source_query,
    )


def _sample_stats(low_confidence: bool = False, query: str = "オリンパス XA") -> CompStats:
    return CompStats(
        query=query,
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


def test_render_terminal_table_preserves_brackets_in_titles_and_queries():
    buf = StringIO()
    console = Console(file=buf, force_terminal=False, width=160)
    item = _sample_scored(
        name="[ジャンク] ゲームボーイ [bold]本体[/bold]",
        junk_signals=("[訳あり]",),
        source_query="[ゲームボーイ]",
    )
    render_terminal_table(
        [item],
        _sample_stats(query="[ゲームボーイ]"),
        title="[gb] search",
        jp_query="[ゲームボーイ]",
        cache_note="cached [hit]",
        console=console,
    )
    out = buf.getvalue()
    assert "[ジャンク] ゲームボーイ [bold]本体[/bold]" in out
    assert "[訳あり]" in out
    assert "[gb] search" in out
    assert "[ゲームボーイ]" in out
    assert "cached [hit]" in out


def test_render_terminal_table_handles_empty_results_and_multi_query():
    buf = StringIO()
    console = Console(file=buf, force_terminal=False, width=140)
    render_terminal_table(
        [],
        [_sample_stats(query="q1"), _sample_stats(low_confidence=True, query="q2")],
        title="multi",
        console=console,
    )
    out = buf.getvalue()
    assert "2 queries (1 low confidence)" in out
    assert "No matching listings found." in out


def test_render_html_report_escapes_xss_and_includes_proxy_links():
    evil = _sample_scored(name='<b>Bad</b><script>alert("xss")</script>', item_id="m777")
    html_doc = render_html_report([evil], _sample_stats(), title='search "<script>"', jp_query="オリンパス XA")

    assert '<script>alert("xss")</script>' not in html_doc
    assert "<script>alert(1)</script>" not in html_doc
    assert "&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;" in html_doc
    assert "https://jp.mercari.com/item/m777" in html_doc
    assert "https://buyee.jp/mercari/item/m777" in html_doc
    assert "https://onemall.jp" in html_doc


def test_write_html_report_creates_parent_dirs(tmp_path):
    target = tmp_path / "nested" / "report.html"
    written = write_html_report(target, "<html>ok</html>")
    assert written == target
    assert target.read_text(encoding="utf-8") == "<html>ok</html>"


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

    long_source = ("a" * 47) + " " + "extra"
    truncated = default_report_path(long_source, reports_dir=tmp_path, now=dt)
    assert truncated.name == f"20261220-163000-{'a' * 47}.html"


def test_render_html_report_uses_sync_onemall_copy_fallback_and_handles_empty_stats_and_no_buyee():
    shop_item = _sample_scored(
        name="ソニー ウォークマン",
        item_id="shop_999",
        discount_pct=None,
        links=build_links("shop_999", "ITEM_TYPE_BEYOND"),
    )
    assert shop_item.links.buyee is None

    html_doc = render_html_report([shop_item], [], title="shop test", jp_query="ソニー ウォークマン")
    assert '<a class="btn btn-buyee"' not in html_doc
    assert "buyee.jp" not in html_doc
    assert "document.execCommand('copy')" in html_doc
    assert "document.createElement('textarea')" in html_doc
    assert "await navigator.clipboard" not in html_doc
    assert "Copied Mercari URL — paste into OneMall" in html_doc
    assert "Could not auto-copy — copy Mercari link manually" in html_doc

    buf = StringIO()
    console = Console(file=buf, force_terminal=False, width=140)
    render_terminal_table([shop_item], [], title="shop test", jp_query="ソニー ウォークマン", console=console)
    assert "shop_999" in buf.getvalue()


def test_render_terminal_html_and_exports_with_php_currency(tmp_path):
    from jp_deal_finder.fx import CurrencyDisplay

    php = CurrencyDisplay(code="PHP", symbol="₱", rate_from_jpy=0.38)
    buf = StringIO()
    console = Console(file=buf, force_terminal=False, width=140)
    render_terminal_table(
        [_sample_scored()],
        _sample_stats(),
        title="olympus xa",
        jp_query="オリンパス XA",
        currency=php,
        console=console,
    )
    term_out = buf.getvalue()
    assert "₱1,710" in term_out
    assert "1 JPY = 0.3800 PHP" in term_out

    html_doc = render_html_report(
        [_sample_scored()],
        _sample_stats(),
        title="olympus xa",
        jp_query="オリンパス XA",
        currency=php,
    )
    assert "₱1,710" in html_doc
    assert "1 JPY = 0.3800 PHP" in html_doc
    assert "₱3,800" in html_doc

    json_path = export_json(tmp_path / "php.json", [_sample_scored()], _sample_stats(), currency=php)
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert payload["currency"] == "PHP"
    assert payload["items"][0]["price_converted"] == 1710.0

    csv_path = export_csv(tmp_path / "php.csv", [_sample_scored()], currency=php)
    with csv_path.open(encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert rows[0]["currency"] == "PHP"
    assert rows[0]["price_converted"] == "1710.0"


def test_render_shutter_flaws_and_ph_vat_footer_and_json(tmp_path):
    from jp_deal_finder.fx import CurrencyDisplay

    php = CurrencyDisplay(code="PHP", symbol="₱", rate_from_jpy=0.40)
    high_listing = Listing(
        id="m_high",
        name="OLYMPUS OM-D E-M1 Mark III",
        price=74000,
        status="ITEM_STATUS_ON_SALE",
        thumbnails=("https://static.mercdn.net/thumb/m_high.jpg",),
        created=datetime(2026, 12, 20, 4, 0, tzinfo=timezone.utc),
        updated=None,
        description="シャッター回数 30772回",
    )
    high_scored = ScoredListing(
        listing=high_listing,
        is_decoy=False,
        decoy_reasons=(),
        junk_tier=JunkTier.NORMAL,
        junk_signals=(),
        discount_pct=15.0,
        deal_score=10.0,
        links=build_links("m_high"),
        source_query="E-M1 Mark III",
        shutter_count=30772,
        flaw_warnings=("コーティング劣化",),
    )
    stats = _sample_stats(query="E-M1 Mark III")

    buf = StringIO()
    console = Console(file=buf, force_terminal=False, width=160)
    render_terminal_table([high_scored], stats, title="em1", currency=php, console=console)
    term_out = buf.getvalue()
    assert "30,772" in term_out
    assert "コーティング劣化" in term_out
    assert "de minimis" in term_out
    assert "12% PH VAT" in term_out

    html_doc = render_html_report([high_scored], stats, title="em1", currency=php)
    assert "30,772 shots" in html_doc
    assert "コーティング劣化" in html_doc
    assert "Est. +12% PH VAT" in html_doc
    assert "de minimis" in html_doc

    json_path = export_json(tmp_path / "vat.json", [high_scored], stats, currency=php)
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    item_json = payload["items"][0]
    assert item_json["shutter_count"] == 30772
    assert item_json["flaw_warnings"] == ["コーティング劣化"]
    assert item_json["est_vat_php"] == 3552.0  # 29600 * 0.12
    assert item_json["est_total_with_vat_php"] == 33152.0

    csv_path = export_csv(tmp_path / "vat.csv", [high_scored], currency=php)
    with csv_path.open(encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert rows[0]["shutter_count"] == "30772"
    assert rows[0]["flaw_warnings"] == "コーティング劣化"
