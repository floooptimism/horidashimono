from __future__ import annotations

import csv
import html
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.markup import escape as rich_escape
from rich.panel import Panel
from rich.table import Table

from jp_deal_finder.fx import JPY_ONLY, CurrencyDisplay, vat_estimate_php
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
    slug = slug[:48].rstrip("-") or "search"
    target_dir = reports_dir if reports_dir is not None else Path("reports")
    return target_dir / f"{ts}-{slug}.html"


def _fmt_yen(amount: float | int | None) -> str:
    if amount is None:
        return "—"
    return f"¥{int(round(amount)):,}"


def _fmt_price(amount: float | int | None, currency: CurrencyDisplay | None = None) -> str:
    if amount is None:
        return "—"
    if currency is None or currency.is_jpy:
        return _fmt_yen(amount)
    return currency.format_dual(amount)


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
    currency: CurrencyDisplay | None = None,
    console: Console | None = None,
) -> None:
    out = console or Console()
    curr = currency or JPY_ONLY
    stats_list = _as_stats_list(comp_stats)
    stats_by_query = {s.query: s for s in stats_list}

    summary_lines: list[str] = []
    safe_title = rich_escape(title)
    safe_jp = rich_escape(jp_query)
    if jp_query and jp_query != title:
        summary_lines.append(f"[bold]Query:[/bold] {safe_title}  →  [cyan]{safe_jp}[/cyan]")
    else:
        summary_lines.append(f"[bold]Query:[/bold] [cyan]{safe_jp or safe_title}[/cyan]")

    if len(stats_list) == 1:
        s = stats_list[0]
        iqr_str = (
            f"{_fmt_price(s.q1_price, curr)} – {_fmt_price(s.q3_price, curr)}"
            if s.q1_price and s.q3_price
            else "—"
        )
        summary_lines.append(
            f"[bold]Sold Comps:[/bold] Median [green]{_fmt_price(s.median_price, curr)}[/green] "
            f"(IQR {iqr_str} | {s.clean_count} clean, {s.excluded_decoys} decoys excluded)"
        )
        if s.low_confidence:
            summary_lines.append("[bold yellow]⚠ Low confidence:[/bold yellow] fewer than 5 clean sold comps; discounts hidden.")
    else:
        low_count = sum(1 for s in stats_list if s.low_confidence)
        summary_lines.append(f"[bold]Multi-query hunt:[/bold] {len(stats_list)} queries ({low_count} low confidence)")

    if not curr.is_jpy:
        summary_lines.append(f"[bold]Currency:[/bold] {rich_escape(curr.code)} (1 JPY = {curr.rate_from_jpy:.4f} {rich_escape(curr.code)})")

    if cache_note:
        summary_lines.append(f"[dim]{rich_escape(cache_note)}[/dim]")

    out.print(Panel("\n".join(summary_lines), title="JP Deal Finder", border_style="blue"))

    if not scored:
        out.print("[yellow]No matching listings found.[/yellow]")
        return

    table = Table(show_header=True, header_style="bold cyan", expand=True)
    table.add_column("#", justify="right", width=3)
    table.add_column("Price", justify="right", width=10 if curr.is_jpy else 20)
    table.add_column("vs Sold", justify="right", width=9)
    table.add_column("Tag", width=15)
    table.add_column("Title", ratio=3)
    table.add_column("ID / Mercari", width=16)

    default_stats = stats_list[0] if stats_list else None
    vat_flagged = 0
    for idx, item in enumerate(scored[:top], start=1):
        stats = stats_by_query.get(item.source_query) or default_stats
        low_conf = stats.low_confidence if stats is not None else True
        disc_str = _fmt_discount(item.discount_pct, low_conf)
        disc_style = "bold green" if (item.discount_pct or 0) >= 25 and not low_conf else "white"

        if item.is_decoy:
            tag_text, tag_style = "DECOY", "magenta"
        else:
            tag_text, tag_style = _junk_label(item.junk_tier)

        title_text = rich_escape(item.listing.name)
        meta_parts: list[str] = []
        if item.shutter_count is not None:
            meta_parts.append(f"[cyan]S:{item.shutter_count:,}[/cyan]")
        if item.flaw_warnings:
            safe_flaws = ", ".join(rich_escape(flaw) for flaw in item.flaw_warnings[:2])
            meta_parts.append(f"[yellow]⚠ {safe_flaws}[/yellow]")
        if item.junk_signals:
            safe_signals = ", ".join(rich_escape(sig) for sig in item.junk_signals[:2])
            meta_parts.append(f"[dim]({safe_signals})[/dim]")
        if meta_parts:
            title_text = f"{title_text} {' '.join(meta_parts)}"

        vat_info = vat_estimate_php(item.listing.price, curr)
        if vat_info is not None and vat_info[0] > 0:
            vat_flagged += 1

        link_markup = f"[link={item.links.mercari}]{rich_escape(item.listing.id)}[/link]"
        table.add_row(
            str(idx),
            _fmt_price(item.listing.price, curr),
            f"[{disc_style}]{disc_str}[/{disc_style}]",
            f"[{tag_style}]{tag_text}[/{tag_style}]",
            title_text,
            link_markup,
        )

    out.print(table)
    if vat_flagged > 0:
        out.print(
            f"[dim]Note: {vat_flagged} item(s) exceed ₱10,000 de minimis — "
            "est. +12% PH VAT applies at customs.[/dim]"
        )


def _scored_to_export_dict(
    item: ScoredListing,
    stats_by_query: dict[str, CompStats],
    currency: CurrencyDisplay | None = None,
) -> dict[str, Any]:
    stats = stats_by_query.get(item.source_query)
    curr = currency or JPY_ONLY
    sold_median = stats.median_price if stats else None
    vat_info = vat_estimate_php(item.listing.price, curr)
    return {
        "id": item.listing.id,
        "name": item.listing.name,
        "price_jpy": item.listing.price,
        "currency": curr.code,
        "fx_rate": curr.rate_from_jpy,
        "price_converted": round(curr.convert(item.listing.price), 2),
        "est_vat_php": vat_info[0] if vat_info is not None else None,
        "est_total_with_vat_php": vat_info[1] if vat_info is not None else None,
        "sold_median_jpy": sold_median,
        "sold_median_converted": round(curr.convert(sold_median), 2) if sold_median is not None else None,
        "low_confidence": stats.low_confidence if stats else True,
        "discount_pct": item.discount_pct,
        "deal_score": item.deal_score,
        "junk_tier": item.junk_tier.value,
        "junk_signals": list(item.junk_signals),
        "shutter_count": item.shutter_count,
        "flaw_warnings": list(item.flaw_warnings),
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
    currency: CurrencyDisplay | None = None,
) -> str:
    curr = currency or JPY_ONLY
    stats_list = _as_stats_list(comp_stats)
    stats_by_query = {s.query: s for s in stats_list}
    default_stats = stats_list[0] if stats_list else None

    safe_title = html.escape(title)
    safe_jp = html.escape(jp_query or title)

    summary_pills: list[str] = []
    if not curr.is_jpy:
        summary_pills.append(
            f'<span class="pill"><strong>FX</strong>: 1 JPY = {curr.rate_from_jpy:.4f} {html.escape(curr.code)}</span>'
        )
    for s in stats_list[:6]:
        warn = " ⚠ low comps" if s.low_confidence else ""
        summary_pills.append(
            f'<span class="pill"><strong>{html.escape(s.query)}</strong>: '
            f'median {html.escape(_fmt_price(s.median_price, curr))} '
            f'({s.clean_count} clean / {s.excluded_decoys} decoys{warn})</span>'
        )

    cards_html: list[str] = []
    vat_flagged = 0
    for item in scored:
        stats = stats_by_query.get(item.source_query) or default_stats
        low_conf = stats.low_confidence if stats is not None else True
        median_price = stats.median_price if stats is not None else None
        disc_val = item.discount_pct if (item.discount_pct is not None and not low_conf) else -999.0
        disc_text = _fmt_discount(item.discount_pct, low_conf)
        thumb = html.escape(item.listing.thumbnails[0]) if item.listing.thumbnails else ""
        safe_name = html.escape(item.listing.name)
        safe_desc = html.escape((item.listing.description or "")[:240])
        safe_mercari = html.escape(item.links.mercari)
        safe_onemall = html.escape(item.links.onemall)
        safe_signals = html.escape(", ".join(item.junk_signals))
        safe_flaws = html.escape(", ".join(item.flaw_warnings))
        safe_query = html.escape(item.source_query)

        badges: list[str] = []
        if item.discount_pct is not None and not low_conf and item.discount_pct > 0:
            badges.append(f'<span class="badge badge-deal">{html.escape(disc_text)} vs sold</span>')
        if item.shutter_count is not None:
            badges.append(f'<span class="badge badge-shutter">{item.shutter_count:,} shots</span>')
        if item.junk_tier is JunkTier.PROMISING_JUNK:
            badges.append('<span class="badge badge-promising">Promising Junk</span>')
        elif item.junk_tier is JunkTier.HARD_JUNK:
            badges.append('<span class="badge badge-hard">Hard Junk</span>')
        if item.is_decoy:
            badges.append('<span class="badge badge-decoy">Decoy</span>')

        vat_info = vat_estimate_php(item.listing.price, curr)
        vat_block = ""
        if vat_info is not None and vat_info[0] > 0:
            vat_flagged += 1
            vat_block = (
                f'<div class="vat-note">Est. +12% PH VAT: ₱{int(round(vat_info[0])):,} '
                f'(total ₱{int(round(vat_info[1])):,})</div>'
            )

        buyee_btn = (
            f'<a class="btn btn-buyee" href="{html.escape(item.links.buyee)}" target="_blank" rel="noopener">Buyee</a>'
            if item.links.buyee
            else ""
        )
        img_tag = f'<img src="{thumb}" alt="" loading="lazy">' if thumb else '<div class="no-img">No Image</div>'
        desc_block = f'<p class="desc">{safe_desc}</p>' if safe_desc else ""
        signals_block = f'<div class="signals">Signals: {safe_signals}</div>' if safe_signals else ""
        flaws_block = f'<div class="flaws">⚠ {safe_flaws}</div>' if safe_flaws else ""
        created_ts = int(item.listing.created.timestamp()) if item.listing.created else 0

        if curr.is_jpy:
            price_html = f'<span class="price">{html.escape(_fmt_yen(item.listing.price))}</span>'
        else:
            price_html = (
                f'<span class="price">{html.escape(curr.format_amount(item.listing.price))} '
                f'<small class="price-jpy">{html.escape(_fmt_yen(item.listing.price))}</small></span>'
            )

        cards_html.append(
            f'<article class="card" '
            f'data-title="{safe_name.lower()}" '
            f'data-price="{item.listing.price}" '
            f'data-discount="{disc_val}" '
            f'data-score="{item.deal_score}" '
            f'data-created="{created_ts}" '
            f'data-junk="{html.escape(item.junk_tier.value)}" '
            f'data-decoy="{str(item.is_decoy).lower()}">'
            f'<div class="thumb-wrap">{img_tag}</div>'
            f'<div class="card-body">'
            f'<div class="badges">{"".join(badges)}</div>'
            f'<div class="price-row">{price_html}'
            f'<span class="comp">Sold med: {html.escape(_fmt_price(median_price, curr))}</span></div>'
            f'{vat_block}'
            f'<h3 class="title">{safe_name}</h3>'
            f'{flaws_block}{signals_block}{desc_block}'
            f'<div class="meta">{safe_query} · {html.escape(item.listing.id)}</div>'
            f'<div class="actions">'
            f'<a class="btn btn-mercari" href="{safe_mercari}" target="_blank" rel="noopener">Mercari JP</a>'
            f'{buyee_btn}'
            f'<button class="btn btn-onemall" type="button" data-url="{safe_mercari}" data-onemall="{safe_onemall}">Copy + OneMall</button>'
            f'</div></div></article>'
        )

    vat_footer = (
        f'<footer class="vat-footer">Note: {vat_flagged} item(s) exceed ₱10,000 de minimis — '
        f'est. +12% PH VAT may apply at customs (excluding shipping/fees).</footer>'
        if vat_flagged > 0
        else ""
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
  .badge-shutter {{ background:rgba(56,189,248,.18); color:#7dd3fc; }}
  .badge-promising {{ background:rgba(245,158,11,.22); color:#fcd34d; }}
  .badge-hard {{ background:rgba(239,68,68,.22); color:#fca5a5; }}
  .badge-decoy {{ background:rgba(192,132,252,.22); color:#e9d5ff; }}
  .price-row {{ display:flex; justify-content:space-between; align-items:baseline; gap:6px; flex-wrap:wrap; }}
  .price {{ font-size:1.15rem; font-weight:700; }}
  .price-jpy {{ font-size:0.8rem; font-weight:500; color:var(--muted); }}
  .vat-note {{ font-size:0.75rem; color:#fcd34d; }}
  .comp {{ font-size:0.8rem; color:var(--muted); }}
  .title {{ margin:0; font-size:0.95rem; line-height:1.35; font-weight:500; }}
  .flaws {{ font-size:0.8rem; color:#fb923c; }}
  .signals {{ font-size:0.8rem; color:#fcd34d; }}
  .vat-footer {{ max-width:1400px; margin:18px auto 0; color:var(--muted); font-size:0.85rem; }}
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
{vat_footer}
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
  let toastTimer = null;
  function showToast(message, ok) {{
    toast.textContent = message;
    toast.style.background = ok ? '#22c55e' : '#f59e0b';
    toast.style.color = ok ? '#052e16' : '#1e293b';
    toast.style.display = 'block';
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {{ toast.style.display = 'none'; }}, 2400);
  }}

  function copyTextSync(text) {{
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.setAttribute('readonly', '');
    ta.style.position = 'fixed';
    ta.style.left = '-9999px';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    let ok = false;
    try {{
      ok = document.execCommand('copy');
    }} catch (_) {{
      ok = false;
    }}
    document.body.removeChild(ta);
    return ok;
  }}

  grid.addEventListener('click', (ev) => {{
    const btn = ev.target.closest('.btn-onemall');
    if (!btn) return;
    const mercariUrl = btn.dataset.url || '';
    const onemallUrl = btn.dataset.onemall || '';
    const copied = copyTextSync(mercariUrl);
    if (copied) {{
      showToast('Copied Mercari URL — paste into OneMall', true);
    }} else if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {{
      navigator.clipboard.writeText(mercariUrl).then(
        () => showToast('Copied Mercari URL — paste into OneMall', true),
        () => showToast('Could not auto-copy — copy Mercari link manually', false)
      );
    }} else {{
      showToast('Could not auto-copy — copy Mercari link manually', false);
    }}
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
    *,
    currency: CurrencyDisplay | None = None,
) -> Path:
    curr = currency or JPY_ONLY
    stats_list = _as_stats_list(comp_stats)
    stats_by_query = {s.query: s for s in stats_list}
    payload = {
        "currency": curr.code,
        "fx_rate": curr.rate_from_jpy,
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
        "items": [_scored_to_export_dict(item, stats_by_query, curr) for item in scored],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def export_csv(
    path: Path,
    scored: list[ScoredListing],
    *,
    currency: CurrencyDisplay | None = None,
) -> Path:
    curr = currency or JPY_ONLY
    fieldnames = [
        "id",
        "name",
        "price_jpy",
        "currency",
        "price_converted",
        "discount_pct",
        "deal_score",
        "junk_tier",
        "junk_signals",
        "shutter_count",
        "flaw_warnings",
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
                    "currency": curr.code,
                    "price_converted": round(curr.convert(item.listing.price), 2),
                    "discount_pct": item.discount_pct,
                    "deal_score": item.deal_score,
                    "junk_tier": item.junk_tier.value,
                    "junk_signals": "|".join(item.junk_signals),
                    "shutter_count": item.shutter_count if item.shutter_count is not None else "",
                    "flaw_warnings": "|".join(item.flaw_warnings),
                    "is_decoy": item.is_decoy,
                    "source_query": item.source_query,
                    "mercari_url": item.links.mercari,
                    "buyee_url": item.links.buyee or "",
                    "onemall_url": item.links.onemall,
                }
            )
    return path
