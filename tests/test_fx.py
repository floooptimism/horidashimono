from jp_deal_finder.cache import SearchCache
from jp_deal_finder.fx import (
    FX_TTL_SECONDS,
    CurrencyDisplay,
    default_currency_code,
    resolve_currency,
    vat_estimate_php,
)


def test_default_currency_is_php_and_env_overrides(monkeypatch):
    monkeypatch.delenv("JP_DEAL_FINDER_CURRENCY", raising=False)
    assert default_currency_code() == "PHP"

    monkeypatch.setenv("JP_DEAL_FINDER_CURRENCY", "usd")
    assert default_currency_code() == "USD"


def test_currency_display_formatting():
    php = CurrencyDisplay(code="PHP", symbol="₱", rate_from_jpy=0.38)
    assert php.convert(5000) == 1900.0
    assert php.format_amount(5000) == "₱1,900"
    assert php.format_dual(5000) == "¥5,000 (₱1,900)"

    usd = CurrencyDisplay(code="USD", symbol="$", rate_from_jpy=0.0067)
    assert usd.format_amount(5000) == "$33.50"
    assert usd.format_dual(5000) == "¥5,000 ($33.50)"

    jpy = CurrencyDisplay(code="JPY", symbol="¥", rate_from_jpy=1.0)
    assert jpy.format_dual(5000) == "¥5,000"


def test_resolve_currency_jpy_and_manual_fx_rate_do_not_call_fetcher(tmp_path):
    called = False

    def fail_fetcher():
        nonlocal called
        called = True
        raise AssertionError("fetcher should not be called")

    cache = SearchCache(tmp_path / "cache.db")
    jpy, warn = resolve_currency("JPY", cache=cache, fetcher=fail_fetcher)
    assert jpy.code == "JPY"
    assert jpy.rate_from_jpy == 1.0
    assert warn is None
    assert called is False

    php, warn2 = resolve_currency("php", fx_rate=0.385, cache=cache, fetcher=fail_fetcher)
    assert php == CurrencyDisplay(code="PHP", symbol="₱", rate_from_jpy=0.385)
    assert warn2 is None
    assert called is False


def test_resolve_currency_uses_cache_and_falls_back_to_stale_when_offline(tmp_path):
    cache = SearchCache(tmp_path / "cache.db")
    calls = 0

    def fake_fetcher():
        nonlocal calls
        calls += 1
        return {"PHP": 0.38, "USD": 0.0067}

    first, warn1 = resolve_currency("PHP", cache=cache, fetcher=fake_fetcher, now=1000.0)
    assert first.rate_from_jpy == 0.38
    assert warn1 is None
    assert calls == 1

    # Within 24h TTL: cache hit, fetcher not called
    second, warn2 = resolve_currency("USD", cache=cache, fetcher=fake_fetcher, now=1000.0 + 3600)
    assert second.code == "USD"
    assert second.rate_from_jpy == 0.0067
    assert warn2 is None
    assert calls == 1

    # Past 24h TTL and fetcher fails -> uses stale cached rate with warning
    def offline_fetcher():
        raise ConnectionError("offline")

    stale, warn3 = resolve_currency(
        "PHP",
        cache=cache,
        fetcher=offline_fetcher,
        now=1000.0 + FX_TTL_SECONDS + 10,
    )
    assert stale.code == "PHP"
    assert stale.rate_from_jpy == 0.38
    assert warn3 is not None and "cached" in warn3.lower()


def test_resolve_currency_offline_without_cache_falls_back_to_jpy(tmp_path):
    cache = SearchCache(tmp_path / "cache.db")

    def offline_fetcher():
        raise RuntimeError("dns error")

    disp, warn = resolve_currency("PHP", cache=cache, fetcher=offline_fetcher)
    assert disp.code == "JPY"
    assert disp.rate_from_jpy == 1.0
    assert warn is not None and "--fx-rate" in warn


def test_resolve_currency_unknown_code_falls_back_to_jpy(tmp_path):
    cache = SearchCache(tmp_path / "cache.db")
    disp, warn = resolve_currency("XYZ", cache=cache, fetcher=lambda: {"PHP": 0.38})
    assert disp.code == "JPY"
    assert warn is not None and "XYZ" in warn


def test_vat_estimate_php_de_minimis_threshold():
    php = CurrencyDisplay(code="PHP", symbol="₱", rate_from_jpy=0.40)
    # 25,000 JPY * 0.40 = ₱10,000 -> under/at de minimis, 0 VAT
    assert vat_estimate_php(25000, php) == (0.0, 10000.0)
    # 20,000 JPY * 0.40 = ₱8,000 -> 0 VAT
    assert vat_estimate_php(20000, php) == (0.0, 8000.0)
    # 50,000 JPY * 0.40 = ₱20,000 -> +12% VAT = ₱2,400, total ₱22,400
    assert vat_estimate_php(50000, php) == (2400.0, 22400.0)

    usd = CurrencyDisplay(code="USD", symbol="$", rate_from_jpy=0.0067)
    assert vat_estimate_php(50000, usd) is None
    assert vat_estimate_php(50000, None) is None
