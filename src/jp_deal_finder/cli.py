from __future__ import annotations

import argparse
import asyncio
import sys
import webbrowser
from collections.abc import Callable
from pathlib import Path

from rich.console import Console
from rich.markup import escape as rich_escape
from rich.panel import Panel
from rich.table import Table

from jp_deal_finder.cache import SearchCache
from jp_deal_finder.client import MercariClient, MercariClientError
from jp_deal_finder.fx import CurrencyDisplay, resolve_currency, vat_estimate_php
from jp_deal_finder.keywords import PRESETS, resolve_query, translate_text
from jp_deal_finder.links import build_links
from jp_deal_finder.models import CompStats, JunkTier, Listing, ScoredListing
from jp_deal_finder.render import (
    default_report_path,
    export_csv,
    export_json,
    render_html_report,
    render_terminal_table,
    write_html_report,
)
from jp_deal_finder.scoring import (
    classify_junk,
    compute_comp_stats,
    detect_decoy,
    extract_flaw_signals,
    parse_shutter_count,
    score_listings,
)


def _add_common_cache_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--cache-path", type=Path, default=None, help="Override SQLite cache database path")
    parser.add_argument("--no-cache", action="store_true", help="Bypass cached results and fetch fresh data")


def _add_currency_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--currency",
        default=None,
        help="Display currency code (default: JP_DEAL_FINDER_CURRENCY or PHP; pass JPY for yen only)",
    )
    parser.add_argument(
        "--fx-rate",
        type=float,
        default=None,
        help="Manual JPY-to-currency rate override (e.g. 0.38 for JPY->PHP)",
    )


def _add_filter_and_output_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--max-price", type=int, default=None, help="Maximum price in JPY")
    parser.add_argument("--min-price", type=int, default=None, help="Minimum price in JPY")
    parser.add_argument("--min-discount", type=float, default=None, help="Minimum discount %% vs sold median")
    parser.add_argument("--limit", type=int, default=60, help="Max listings to fetch per search (default: 60)")
    parser.add_argument("--top", type=int, default=25, help="Rows to show in terminal table (default: 25)")
    parser.add_argument("--deep", type=int, default=0, help="Fetch full descriptions for top N listings")
    parser.add_argument("--show-decoys", action="store_true", help="Include decoy listings in terminal output")
    parser.add_argument("--hide-hard-junk", action="store_true", help="Hide hard-junk listings from output")
    parser.add_argument(
        "--exclude",
        action="append",
        default=None,
        help="Exclude keyword(s) from sold comps & results (repeatable or comma-separated, case-insensitive)",
    )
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
    _add_currency_args(p_search)
    _add_common_cache_args(p_search)

    p_hunt = sub.add_parser("hunt", help="Run a bundled multi-query preset sweep")
    p_hunt.add_argument("--preset", required=True, choices=sorted(PRESETS.keys()), help="Preset name")
    _add_filter_and_output_args(p_hunt)
    _add_currency_args(p_hunt)
    _add_common_cache_args(p_hunt)

    p_inspect = sub.add_parser("inspect", help="Inspect full details for a Mercari item ID")
    p_inspect.add_argument("item_id", help="Mercari listing ID (e.g. m90925725213)")
    p_inspect.add_argument("--translate", action="store_true", help="Translate Japanese description to English")
    _add_currency_args(p_inspect)
    _add_common_cache_args(p_inspect)

    sub.add_parser("presets", help="List available hunt presets")

    p_clear = sub.add_parser("cache-clear", help="Clear the local SQLite cache")
    p_clear.add_argument("--cache-path", type=Path, default=None, help="Override SQLite cache database path")

    return parser


def _parse_exclude_terms(raw: list[str] | None) -> tuple[str, ...]:
    if not raw:
        return ()
    terms: list[str] = []
    seen: set[str] = set()
    for entry in raw:
        for part in entry.split(","):
            cleaned = part.strip()
            if not cleaned:
                continue
            key = cleaned.lower()
            if key not in seen:
                seen.add(key)
                terms.append(cleaned)
    return tuple(terms)


def _apply_exclude(listings: list[Listing], exclude_terms: tuple[str, ...]) -> list[Listing]:
    if not exclude_terms:
        return listings
    needles = tuple(term.lower() for term in exclude_terms)
    out: list[Listing] = []
    for item in listings:
        haystack = f"{item.name}\n{item.description or ''}".lower()
        if any(needle in haystack for needle in needles):
            continue
        out.append(item)
    return out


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
    currency: CurrencyDisplay,
    console: Console,
) -> None:
    render_terminal_table(
        terminal_items,
        comp_stats,
        title=title,
        jp_query=jp_query,
        top=args.top,
        cache_note=cache_note,
        currency=currency,
        console=console,
    )

    if not args.no_html:
        html_path = args.html or default_report_path(title)
        html_doc = render_html_report(report_items, comp_stats, title=title, jp_query=jp_query, currency=currency)
        written = write_html_report(html_path, html_doc)
        console.print(f"[green]HTML report saved:[/green] {rich_escape(str(written.resolve()))}")
        if args.open_browser:
            webbrowser.open(written.resolve().as_uri())

    if args.json_path is not None:
        written_json = export_json(args.json_path, terminal_items, comp_stats, currency=currency)
        console.print(f"[green]JSON exported:[/green] {rich_escape(str(written_json.resolve()))}")

    if args.csv_path is not None:
        written_csv = export_csv(args.csv_path, terminal_items, currency=currency)
        console.print(f"[green]CSV exported:[/green] {rich_escape(str(written_csv.resolve()))}")


async def _handle_search(
    args: argparse.Namespace,
    client: MercariClient,
    currency: CurrencyDisplay,
    console: Console,
) -> int:
    resolved = resolve_query(args.query, junk_mode=args.junk, translate=args.translate)
    if resolved.warning:
        console.print(f"[yellow]{rich_escape(resolved.warning)}[/yellow]")

    exclude_terms = _parse_exclude_terms(args.exclude)
    pair = await client.fetch_search_pair(
        resolved.active_query,
        resolved.sold_query,
        price_min=args.min_price,
        price_max=args.max_price,
        limit=args.limit,
        no_cache=args.no_cache,
    )

    filtered_sold = _apply_exclude(pair.sold, exclude_terms)
    filtered_active = _apply_exclude(pair.active, exclude_terms)

    comp_stats = compute_comp_stats(resolved.sold_query, filtered_sold)
    initial_scored = score_listings(filtered_active, comp_stats, junk_mode=args.junk, source_query=resolved.sold_query)

    if args.deep > 0:
        non_decoys = [s.listing for s in initial_scored if not s.is_decoy]
        enriched = await client.enrich_items(non_decoys, args.deep)
        enriched_by_id = {item.id: item for item in enriched}
        merged_active = _apply_exclude(
            [enriched_by_id.get(item.id, item) for item in filtered_active],
            exclude_terms,
        )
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
    if exclude_terms:
        cache_note = f"{cache_note} · Excluded: {', '.join(exclude_terms)}"
    _emit_outputs(
        terminal_items=filtered_terminal,
        report_items=filtered_report,
        comp_stats=comp_stats,
        title=args.query,
        jp_query=resolved.active_query,
        args=args,
        cache_note=cache_note,
        currency=currency,
        console=console,
    )
    return 0


async def _handle_hunt(
    args: argparse.Namespace,
    client: MercariClient,
    currency: CurrencyDisplay,
    console: Console,
) -> int:
    preset = PRESETS[args.preset]
    junk_mode = bool(preset["junk_mode"])
    queries: tuple[str, ...] = preset["queries"]  # type: ignore[assignment]
    exclude_terms = _parse_exclude_terms(args.exclude)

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
        filtered_sold = _apply_exclude(pair.sold, exclude_terms)
        filtered_active = _apply_exclude(pair.active, exclude_terms)
        stats = compute_comp_stats(resolved.sold_query, filtered_sold)
        all_stats.append(stats)
        scored = score_listings(filtered_active, stats, junk_mode=junk_mode, source_query=resolved.sold_query)
        for s in scored:
            if s.listing.id not in seen_ids:
                seen_ids.add(s.listing.id)
                all_scored.append(s)

    all_scored.sort(key=lambda s: (s.listing.price <= 0, -s.deal_score, s.listing.price))

    if args.deep > 0:
        candidates = [s.listing for s in all_scored if not s.is_decoy]
        enriched = await client.enrich_items(candidates, args.deep)
        enriched_by_id = {item.id: item for item in enriched}
        stats_by_q = {st.query: st for st in all_stats}
        rescored: list[ScoredListing] = []
        for s in all_scored:
            updated_listing = enriched_by_id.get(s.listing.id, s.listing)
            if not _apply_exclude([updated_listing], exclude_terms):
                continue
            st = stats_by_q[s.source_query]
            rescored.extend(score_listings([updated_listing], st, junk_mode=junk_mode, source_query=s.source_query))
        all_scored = sorted(rescored, key=lambda s: (s.listing.price <= 0, -s.deal_score, s.listing.price))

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

    cache_note = f"Preset '{args.preset}': {len(queries)} queries ({cached_hits} cached active)"
    if exclude_terms:
        cache_note = f"{cache_note} · Excluded: {', '.join(exclude_terms)}"
    _emit_outputs(
        terminal_items=filtered_terminal,
        report_items=filtered_report,
        comp_stats=all_stats,
        title=f"preset:{args.preset}",
        jp_query=", ".join(queries),
        args=args,
        cache_note=cache_note,
        currency=currency,
        console=console,
    )
    return 0


async def _handle_inspect(
    args: argparse.Namespace,
    client: MercariClient,
    currency: CurrencyDisplay,
    console: Console,
) -> int:
    item = await client.get_item(args.item_id)
    if item is None:
        console.print(f"[red]Listing {rich_escape(args.item_id)} not found or deleted (403/404).[/red]")
        return 1

    is_decoy, decoy_reasons = detect_decoy(item.name, item.description)
    junk_tier, junk_signals = classify_junk(item.name, item.description)
    shutter_count = parse_shutter_count(item.name, item.description)
    flaw_warnings = extract_flaw_signals(item.name, item.description)
    vat_info = vat_estimate_php(item.price, currency)
    links = build_links(item.id, item.item_type)

    safe_desc = rich_escape(item.description) if item.description else "(no description)"
    desc_display = safe_desc
    if args.translate and item.description:
        translated, warning = translate_text(item.description)
        if warning:
            console.print(f"[yellow]{rich_escape(warning)}[/yellow]")
        else:
            desc_display = f"{rich_escape(translated)}\n\n[dim]Original JP:[/dim]\n{safe_desc}"

    safe_name = rich_escape(item.name)
    safe_status = rich_escape(item.status)
    price_str = currency.format_dual(item.price)
    lines = [
        f"[bold]Title:[/bold] {safe_name}",
        f"[bold]Price:[/bold] {price_str}  |  [bold]Status:[/bold] {safe_status}  |  [bold]Likes:[/bold] {item.num_likes if item.num_likes is not None else '—'}",
    ]
    if vat_info is not None and vat_info[0] > 0:
        lines.append(
            f"[bold]Est. PH Landed:[/bold] +12% VAT ₱{int(round(vat_info[0])):,} "
            f"→ est. total [yellow]₱{int(round(vat_info[1])):,}[/yellow] "
            "[dim](exceeds ₱10,000 de minimis)[/dim]"
        )
    lines.append(f"[bold]Junk Tier:[/bold] {junk_tier.value} ({', '.join(rich_escape(s) for s in junk_signals) or 'none'})")
    if shutter_count is not None:
        lines.append(f"[bold]Shutter Count:[/bold] [cyan]{shutter_count:,}[/cyan]")
    if flaw_warnings:
        safe_flaws = ", ".join(rich_escape(f) for f in flaw_warnings)
        lines.append(f"[bold]Flaw Warnings:[/bold] [yellow]{safe_flaws}[/yellow]")
    lines.extend(
        [
            f"[bold]Decoy:[/bold] {'yes (' + ', '.join(rich_escape(r) for r in decoy_reasons) + ')' if is_decoy else 'no'}",
            f"[bold]Mercari JP:[/bold] {links.mercari}",
            f"[bold]Buyee:[/bold] {links.buyee or 'N/A (Mercari Shops)'}",
            f"[bold]OneMall:[/bold] {links.onemall} (paste Mercari URL)",
            "",
            f"[bold]Description:[/bold]\n{desc_display}",
        ]
    )
    console.print(Panel("\n".join(lines), title=f"Inspect {rich_escape(item.id)}", border_style="cyan"))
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
    fx_fetcher: Callable[[], dict[str, float]] | None = None,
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
        out.print(f"[green]Cleared {removed} cached entries from {rich_escape(str(cache.db_path))}.[/green]")
        return 0

    currency, fx_warning = resolve_currency(
        args.currency,
        fx_rate=args.fx_rate,
        cache=cache,
        no_cache=args.no_cache,
        fetcher=fx_fetcher,
    )
    if fx_warning:
        out.print(f"[yellow]{rich_escape(fx_warning)}[/yellow]")

    client = client_factory(cache) if client_factory is not None else MercariClient(cache=cache)
    try:
        if args.command == "search":
            return asyncio.run(_handle_search(args, client, currency, out))
        if args.command == "hunt":
            return asyncio.run(_handle_hunt(args, client, currency, out))
        if args.command == "inspect":
            return asyncio.run(_handle_inspect(args, client, currency, out))
    except MercariClientError as exc:
        out.print(f"[bold red]Error:[/bold red] {rich_escape(str(exc))}")
        return 1
    return 0


def main() -> None:
    sys.exit(run_cli())
