from __future__ import annotations

import json
import os
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass

from jp_deal_finder.cache import SearchCache

DEFAULT_CURRENCY = "PHP"
PH_DE_MINIMIS_PHP = 10_000.0
PH_VAT_RATE = 0.12
FX_TTL_SECONDS = 24 * 60 * 60
FX_ENDPOINT_JPY = "https://open.er-api.com/v6/latest/JPY"

CURRENCY_SYMBOLS: dict[str, str] = {
    "JPY": "¥",
    "PHP": "₱",
    "USD": "$",
    "EUR": "€",
    "GBP": "£",
    "AUD": "A$",
    "CAD": "C$",
    "SGD": "S$",
    "HKD": "HK$",
    "KRW": "₩",
    "TWD": "NT$",
    "MYR": "RM",
    "THB": "฿",
    "IDR": "Rp",
    "VND": "₫",
}

ZERO_DECIMAL_CURRENCIES: frozenset[str] = frozenset({"JPY", "PHP", "KRW", "TWD", "IDR", "VND"})


def symbol_for(code: str) -> str:
    upper = code.upper()
    return CURRENCY_SYMBOLS.get(upper, f"{upper} ")


def default_currency_code() -> str:
    env_override = os.environ.get("JP_DEAL_FINDER_CURRENCY")
    if env_override and env_override.strip():
        return env_override.strip().upper()
    return DEFAULT_CURRENCY


@dataclass(frozen=True)
class CurrencyDisplay:
    code: str
    symbol: str
    rate_from_jpy: float

    @property
    def is_jpy(self) -> bool:
        return self.code.upper() == "JPY"

    def convert(self, jpy: float | int) -> float:
        return float(jpy) * self.rate_from_jpy

    def format_amount(self, jpy: float | int) -> str:
        converted = self.convert(jpy)
        if self.code.upper() in ZERO_DECIMAL_CURRENCIES:
            return f"{self.symbol}{int(round(converted)):,}"
        return f"{self.symbol}{converted:,.2f}"

    def format_dual(self, jpy: float | int) -> str:
        jpy_str = f"¥{int(round(jpy)):,}"
        if self.is_jpy:
            return jpy_str
        return f"{jpy_str} ({self.format_amount(jpy)})"


JPY_ONLY = CurrencyDisplay(code="JPY", symbol="¥", rate_from_jpy=1.0)


def fetch_jpy_rates(timeout: float = 5.0) -> dict[str, float]:
    """Fetch latest JPY exchange rates from open.er-api.com (no API key needed)."""
    req = urllib.request.Request(
        FX_ENDPOINT_JPY,
        headers={"User-Agent": "jp-deal-finder/0.1"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
        data = json.loads(resp.read().decode("utf-8"))
    rates = data.get("rates")
    if not isinstance(rates, dict) or not rates:
        raise ValueError("FX API response missing 'rates' dictionary")
    return {str(k).upper(): float(v) for k, v in rates.items()}


def resolve_currency(
    currency: str | None = None,
    *,
    fx_rate: float | None = None,
    cache: SearchCache | None = None,
    no_cache: bool = False,
    fetcher: Callable[[], dict[str, float]] | None = None,
    now: float | None = None,
) -> tuple[CurrencyDisplay, str | None]:
    """Resolve target currency and JPY->target FX rate with SQLite caching and graceful fallback."""
    code = (currency or default_currency_code()).strip().upper()
    if not code or code == "JPY":
        return JPY_ONLY, None

    if fx_rate is not None:
        if fx_rate <= 0:
            return JPY_ONLY, f"Invalid --fx-rate {fx_rate}; showing JPY only."
        return CurrencyDisplay(code=code, symbol=symbol_for(code), rate_from_jpy=float(fx_rate)), None

    rates: dict[str, float] | None = None
    if cache is not None and not no_cache:
        rates = cache.get_fx_rates("JPY", FX_TTL_SECONDS, now=now)

    if rates is None:
        fetch_fn = fetcher or fetch_jpy_rates
        try:
            rates = fetch_fn()
            if cache is not None:
                cache.set_fx_rates("JPY", rates, now=now)
        except Exception as exc:  # noqa: BLE001
            stale = cache.get_fx_rates("JPY", None, now=now) if cache is not None else None
            if stale and code in stale:
                return (
                    CurrencyDisplay(code=code, symbol=symbol_for(code), rate_from_jpy=stale[code]),
                    f"FX fetch failed ({exc}); using stale cached JPY->{code} rate ({stale[code]:.4f}).",
                )
            return (
                JPY_ONLY,
                f"Could not fetch JPY->{code} FX rate ({exc}); pass --fx-rate <rate> or showing JPY only.",
            )

    if code not in rates or rates[code] <= 0:
        return JPY_ONLY, f"Unknown currency code '{code}'; showing JPY only."

    return CurrencyDisplay(code=code, symbol=symbol_for(code), rate_from_jpy=float(rates[code])), None


def vat_estimate_php(
    jpy_price: float | int,
    currency: CurrencyDisplay | None,
) -> tuple[float, float] | None:
    """Return (est_vat_php, est_total_with_vat_php) when currency is PHP.

    Items converted to <= ₱10,000 fall under the PH de minimis threshold (0 VAT).
    Items > ₱10,000 incur an estimated +12% VAT. Returns None for non-PHP currencies.
    """
    if currency is None or currency.code.upper() != "PHP":
        return None
    price_php = currency.convert(jpy_price)
    if price_php <= PH_DE_MINIMIS_PHP:
        return 0.0, round(price_php, 2)
    vat = round(price_php * PH_VAT_RATE, 2)
    total = round(price_php + vat, 2)
    return vat, total
