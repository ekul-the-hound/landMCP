"""Unit tests for CostarScraper. All network I/O is mocked."""

from __future__ import annotations

import time
from unittest.mock import AsyncMock, patch

import pytest

from models.commercial import MarketStats
from services.costar_scraper import (
    AuthenticationError,
    CostarScraper,
    RateLimitError,
    ScrapingError,
    ValidationError,
    _RateLimiter,
)


# -- sample market report HTML --------------------------------------------
MARKET_REPORT = """
<html><body>
<div class="market-stats">
  <table>
    <tr><td>Vacancy Rate</td><td>8.0%</td></tr>
    <tr><td>Net Absorption</td><td>50K SF</td></tr>
    <tr><td>Rent Growth 1yr</td><td>4.5%</td></tr>
    <tr><td>Rent Growth 3yr</td><td>3.8%</td></tr>
    <tr><td>Rent Growth 5yr</td><td>4.2%</td></tr>
    <tr><td>Average Asking Rent</td><td>$8.50</td></tr>
    <tr><td>Median Asking Rent</td><td>$8.00</td></tr>
    <tr><td>Min Asking Rent</td><td>$5.00</td></tr>
    <tr><td>Max Asking Rent</td><td>$14.00</td></tr>
    <tr><td>Avg Price Per SF</td><td>$120</td></tr>
    <tr><td>Avg Cap Rate</td><td>6.5%</td></tr>
    <tr><td>Sales Volume</td><td>$1.2B</td></tr>
    <tr><td>Available Space</td><td>2.5M SF</td></tr>
  </table>
</div>
</body></html>
"""

TILE_REPORT = """
<html><body>
<div data-stat="Vacancy Rate" data-value="7.2%"></div>
<div class="stat-tile">
  <span class="stat-label">Net Absorption</span>
  <span class="stat-value">-15K SF</span>
</div>
</body></html>
"""


# -- init / credentials ----------------------------------------------------
def test_init_defaults(monkeypatch):
    monkeypatch.delenv("COSTAR_USERNAME", raising=False)
    monkeypatch.delenv("COSTAR_PASSWORD", raising=False)
    s = CostarScraper()
    assert s._rate._max == 3  # stricter than listing scrapers
    assert s.has_credentials is False


def test_credentials_from_env(monkeypatch):
    monkeypatch.setenv("COSTAR_USERNAME", "u")
    monkeypatch.setenv("COSTAR_PASSWORD", "p")
    s = CostarScraper()
    assert s.has_credentials is True


def test_credentials_explicit_override_env(monkeypatch):
    monkeypatch.setenv("COSTAR_USERNAME", "env_user")
    s = CostarScraper(username="arg_user", password="arg_pw")
    assert s.username == "arg_user"
    assert s.has_credentials is True


# -- URL building ----------------------------------------------------------
def test_build_market_url():
    url = CostarScraper._build_market_url("Dallas-Fort Worth", "industrial")
    assert url == "https://www.costar.com/market/dallas-fort-worth/industrial"


def test_slugify():
    assert CostarScraper._slugify("San Antonio, TX") == "san-antonio-tx"


# -- percent parsing -------------------------------------------------------
def test_pct_to_fraction_with_sign():
    f = CostarScraper._pct_to_fraction
    assert f("8.0%") == 0.08
    assert f("4.5%") == 0.045
    assert f("-2.0%") == -0.02
    assert f(8) == 0.08          # bare whole-percent number
    assert f(0.08) == 0.08       # already a fraction
    assert f(None) is None
    assert f("n/a") is None

# -- number expansion ------------------------------------------------------
def test_expand_number_suffixes():
    e = CostarScraper._expand_number
    assert e("$1.2B") == 1_200_000_000.0
    assert e("2.5M SF") == 2_500_000.0
    assert e("50K SF") == 50_000.0
    assert e("-15K SF") == -15_000.0
    assert e("$1,250,000") == 1_250_000.0
    assert e("$120") == 120.0
    assert e(None) is None


# -- label/value extraction ------------------------------------------------
def test_extract_label_value_map_table():
    s = CostarScraper()
    from bs4 import BeautifulSoup

    table = s._extract_label_value_map(BeautifulSoup(MARKET_REPORT, "html.parser"))
    assert table["vacancy rate"] == "8.0%"
    assert table["sales volume"] == "$1.2B"


def test_extract_label_value_map_tiles():
    s = CostarScraper()
    from bs4 import BeautifulSoup

    table = s._extract_label_value_map(BeautifulSoup(TILE_REPORT, "html.parser"))
    assert table["vacancy rate"] == "7.2%"
    assert table["net absorption"] == "-15K SF"


# -- full normalization ----------------------------------------------------
def test_normalize_market_html():
    s = CostarScraper()
    stats = s._normalize_market_html(MARKET_REPORT, "Dallas", "industrial")
    assert isinstance(stats, MarketStats)
    assert stats.area == "Dallas"
    assert stats.property_type == "industrial"
    assert stats.vacancy_rate == 0.08
    assert stats.absorption_rate == 50_000.0
    assert stats.rent_growth_1yr == 0.045
    assert stats.rent_growth_3yr == 0.038
    assert stats.rent_growth_5yr == 0.042
    assert stats.asking_rent_avg == 8.50
    assert stats.asking_rent_median == 8.00
    assert stats.asking_rent_min == 5.00
    assert stats.asking_rent_max == 14.00
    assert stats.sale_price_per_sf == 120.0
    assert stats.sale_cap_rate == 0.065
    assert stats.sale_volume_1yr == 1_200_000_000.0
    assert stats.available_space == 2_500_000.0
    assert stats.source == "costar"


def test_normalize_negative_absorption():
    s = CostarScraper()
    stats = s._normalize_market_html(TILE_REPORT, "Austin", "office")
    assert stats.vacancy_rate == pytest.approx(0.072)
    assert stats.absorption_rate == -15_000.0


def test_normalize_missing_metrics_are_none():
    s = CostarScraper()
    stats = s._normalize_market_html(
        "<html><body><table></table></body></html>", "Tyler", "retail"
    )
    assert stats.vacancy_rate is None
    assert stats.absorption_rate is None
    assert stats.area == "Tyler"


# -- async: get_market_stats + getters (mocked HTTP) ----------------------
@pytest.mark.asyncio
async def test_get_market_stats_mocked():
    s = CostarScraper(jitter=False)
    with patch.object(s, "_http_get", new=AsyncMock(return_value=MARKET_REPORT)):
        stats = await s.get_market_stats("Dallas", "industrial")
    assert stats.vacancy_rate == 0.08


@pytest.mark.asyncio
async def test_get_vacancy_rate_mocked():
    s = CostarScraper(jitter=False)
    with patch.object(s, "_http_get", new=AsyncMock(return_value=MARKET_REPORT)):
        v = await s.get_vacancy_rate("Dallas", "industrial")
    assert v == 0.08


@pytest.mark.asyncio
async def test_get_absorption_rate_mocked():
    s = CostarScraper(jitter=False)
    with patch.object(s, "_http_get", new=AsyncMock(return_value=MARKET_REPORT)):
        a = await s.get_absorption_rate("Dallas", "industrial")
    assert a == 50_000.0


@pytest.mark.asyncio
async def test_get_rent_growth_rates_mocked():
    s = CostarScraper(jitter=False)
    with patch.object(s, "_http_get", new=AsyncMock(return_value=MARKET_REPORT)):
        g = await s.get_rent_growth_rates("Dallas", "industrial")
    assert g == {"1yr": 0.045, "3yr": 0.038, "5yr": 0.042}


@pytest.mark.asyncio
async def test_get_sales_rates_mocked():
    s = CostarScraper(jitter=False)
    with patch.object(s, "_http_get", new=AsyncMock(return_value=MARKET_REPORT)):
        sales = await s.get_sales_rates("Dallas", "industrial")
    assert sales == {
        "avg_price_per_sf": 120.0,
        "avg_cap_rate": 0.065,
        "volume_1yr": 1_200_000_000.0,
    }


@pytest.mark.asyncio
async def test_get_asking_rents_mocked():
    s = CostarScraper(jitter=False)
    with patch.object(s, "_http_get", new=AsyncMock(return_value=MARKET_REPORT)):
        rents = await s.get_asking_rents("Dallas", "industrial")
    assert rents == {"avg": 8.50, "median": 8.00, "min": 5.00, "max": 14.00}


@pytest.mark.asyncio
async def test_get_available_space_mocked():
    s = CostarScraper(jitter=False)
    with patch.object(s, "_http_get", new=AsyncMock(return_value=MARKET_REPORT)):
        space = await s.get_available_space("Dallas", "industrial")
    assert space == 2_500_000.0


# -- login behavior --------------------------------------------------------
@pytest.mark.asyncio
async def test_ensure_login_noop_without_credentials(monkeypatch):
    monkeypatch.delenv("COSTAR_USERNAME", raising=False)
    monkeypatch.delenv("COSTAR_PASSWORD", raising=False)
    s = CostarScraper()
    # Should not touch the network or set logged-in.
    await s._ensure_login()
    assert s._logged_in is False


@pytest.mark.asyncio
async def test_ensure_login_success(monkeypatch):
    s = CostarScraper(username="u", password="p", jitter=False)

    class FakeResp:
        status = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    class FakeSession:
        closed = False

        def post(self, *a, **k):
            return FakeResp()

    with patch.object(s, "_get_session", new=AsyncMock(return_value=FakeSession())):
        await s._ensure_login()
    assert s._logged_in is True


@pytest.mark.asyncio
async def test_ensure_login_rejected_raises(monkeypatch):
    s = CostarScraper(username="u", password="bad", jitter=False)

    class FakeResp:
        status = 401

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    class FakeSession:
        closed = False

        def post(self, *a, **k):
            return FakeResp()

    with patch.object(s, "_get_session", new=AsyncMock(return_value=FakeSession())):
        with pytest.raises(AuthenticationError):
            await s._ensure_login()


# -- async: retry ----------------------------------------------------------
@pytest.mark.asyncio
async def test_with_retry_succeeds_after_failures():
    s = CostarScraper(jitter=False)
    calls = {"n": 0}

    async def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise ScrapingError("boom")
        return "ok"

    with patch("asyncio.sleep", new=AsyncMock()):
        result = await s._with_retry(flaky, what="test")
    assert result == "ok"


@pytest.mark.asyncio
async def test_with_retry_does_not_retry_auth_errors():
    s = CostarScraper(jitter=False)
    calls = {"n": 0}

    async def auth_fail():
        calls["n"] += 1
        raise AuthenticationError("nope")

    with patch("asyncio.sleep", new=AsyncMock()):
        with pytest.raises(AuthenticationError):
            await s._with_retry(auth_fail, what="test")
    assert calls["n"] == 1  # not retried


# -- async: HTTP error handling -------------------------------------------
@pytest.mark.asyncio
async def test_http_get_429_raises_ratelimit(monkeypatch):
    monkeypatch.delenv("COSTAR_USERNAME", raising=False)
    monkeypatch.delenv("COSTAR_PASSWORD", raising=False)
    s = CostarScraper(jitter=False)

    class FakeResp:
        status = 429

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def text(self):
            return ""

    class FakeSession:
        closed = False

        def get(self, *a, **k):
            return FakeResp()

    with patch.object(s, "_get_session", new=AsyncMock(return_value=FakeSession())):
        with pytest.raises(RateLimitError):
            await s._http_get("https://www.costar.com/market/x/y")


@pytest.mark.asyncio
async def test_http_get_403_raises_auth(monkeypatch):
    monkeypatch.delenv("COSTAR_USERNAME", raising=False)
    monkeypatch.delenv("COSTAR_PASSWORD", raising=False)
    s = CostarScraper(jitter=False)

    class FakeResp:
        status = 403

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def text(self):
            return ""

    class FakeSession:
        closed = False

        def get(self, *a, **k):
            return FakeResp()

    with patch.object(s, "_get_session", new=AsyncMock(return_value=FakeSession())):
        with pytest.raises(AuthenticationError):
            await s._http_get("https://www.costar.com/market/x/y")


# -- context manager closes session ---------------------------------------
@pytest.mark.asyncio
async def test_context_manager_closes():
    closed = {"v": False}

    class FakeSession:
        closed = False

        async def close(self):
            closed["v"] = True

    async with CostarScraper(jitter=False) as s:
        s._session = FakeSession()
    assert closed["v"] is True


# -- rate limiter ----------------------------------------------------------
@pytest.mark.asyncio
async def test_rate_limiter_blocks_when_exceeded():
    limiter = _RateLimiter(max_calls=2, period=0.3)
    start = time.monotonic()
    await limiter.acquire()
    await limiter.acquire()
    await limiter.acquire()
    elapsed = time.monotonic() - start
    assert elapsed >= 0.25
