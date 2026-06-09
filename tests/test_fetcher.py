"""Unit tests for LandcomFetcher. External I/O (Apify, HTTP) is mocked."""

from __future__ import annotations

import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from models.property import SearchQuery
from services.landcom_fetcher import (
    ApifyAPIError,
    LandcomFetcher,
    PropertyValidationError,
    ScrapingError,
    _RateLimiter,
)


# -- source auto-detection -------------------------------------------------
def test_source_apify_when_key_present():
    f = LandcomFetcher(apify_api_key="secret")
    assert f.source == "apify"


def test_source_scrape_when_no_key(monkeypatch):
    monkeypatch.delenv("APIFY_API_KEY", raising=False)
    f = LandcomFetcher(apify_api_key=None)
    assert f.source == "scrape"


# -- normalization ---------------------------------------------------------
def test_normalize_computes_price_per_acre():
    f = LandcomFetcher(apify_api_key="x")
    raw = {"id": "p1", "price": 50000, "acres": 10, "city": "Tyler", "state": "TX"}
    prop = f.normalize_raw_property(raw, source="apify")
    assert prop.price_per_acre == 5000.0
    assert prop.property_id == "p1"


def test_normalize_missing_fields_default_gracefully():
    f = LandcomFetcher(apify_api_key="x")
    raw = {"id": "p2", "price": 12000, "acres": 4}
    prop = f.normalize_raw_property(raw, source="apify")
    assert prop.address == ""
    assert prop.amenities == []
    assert prop.property_type == "residential_land"


def test_normalize_zero_acres_raises():
    f = LandcomFetcher(apify_api_key="x")
    with pytest.raises(PropertyValidationError):
        f.normalize_raw_property({"id": "p3", "price": 1000, "acres": 0}, "apify")


def test_normalize_missing_id_raises():
    f = LandcomFetcher(apify_api_key="x")
    with pytest.raises(PropertyValidationError):
        f.normalize_raw_property({"price": 1000, "acres": 5}, "apify")


def test_to_float_parses_currency_strings():
    assert LandcomFetcher._to_float("$50,000") == 50000.0
    assert LandcomFetcher._to_float("10.5 acres") == 10.5
    assert LandcomFetcher._to_float(None) is None


# -- URL building ----------------------------------------------------------
def test_build_search_url_includes_params():
    q = SearchQuery(area="Smith County TX", min_acres=5, max_acres=50,
                    max_price=200000, area_type="county")
    url = LandcomFetcher._build_search_url(q, page=2)
    assert "smith-county-tx" in url
    assert "lot_size_min=5" in url
    assert "price_max=200000" in url
    assert "page=2" in url


# -- rate limiter ----------------------------------------------------------
@pytest.mark.asyncio
async def test_rate_limiter_blocks_over_limit():
    rl = _RateLimiter(max_calls=2, period=0.5)
    start = time.monotonic()
    await rl.acquire()
    await rl.acquire()
    await rl.acquire()  # third must wait for the window
    elapsed = time.monotonic() - start
    assert elapsed >= 0.4, elapsed


# -- retry logic -----------------------------------------------------------
@pytest.mark.asyncio
async def test_with_retry_succeeds_after_failures():
    f = LandcomFetcher(apify_api_key="x")
    calls = {"n": 0}

    async def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise ScrapingError("boom")
        return "ok"

    with patch("services.landcom_fetcher.RETRY_DELAYS", (0.01, 0.01, 0.01)):
        result = await f._with_retry(flaky, what="test")
    assert result == "ok"
    assert calls["n"] == 3


@pytest.mark.asyncio
async def test_with_retry_exhausts_and_raises():
    f = LandcomFetcher(apify_api_key="x")

    async def always_fail():
        raise ScrapingError("nope")

    with patch("services.landcom_fetcher.RETRY_DELAYS", (0.01, 0.01, 0.01)):
        with pytest.raises(ScrapingError):
            await f._with_retry(always_fail, what="test")


# -- Apify path (mocked client) -------------------------------------------
@pytest.mark.asyncio
async def test_apify_run_actor_returns_items():
    f = LandcomFetcher(apify_api_key="x")

    mock_page = MagicMock()
    mock_page.items = [{"id": "p1", "price": 5000, "acres": 1}]

    mock_dataset = MagicMock()
    mock_dataset.list_items = AsyncMock(return_value=mock_page)

    mock_actor = MagicMock()
    mock_actor.call = AsyncMock(return_value={"defaultDatasetId": "ds1"})

    mock_client = MagicMock()
    mock_client.actor = MagicMock(return_value=mock_actor)
    mock_client.dataset = MagicMock(return_value=mock_dataset)

    f._apify_client = mock_client
    items = await f.apify_run_actor("zen-studio/land-com-scraper-pro", {"area": "x"})
    assert items == [{"id": "p1", "price": 5000, "acres": 1}]


@pytest.mark.asyncio
async def test_apify_run_actor_no_dataset_raises():
    f = LandcomFetcher(apify_api_key="x")
    mock_actor = MagicMock()
    mock_actor.call = AsyncMock(return_value={})  # no defaultDatasetId
    mock_client = MagicMock()
    mock_client.actor = MagicMock(return_value=mock_actor)
    f._apify_client = mock_client
    with pytest.raises(ApifyAPIError):
        await f.apify_run_actor("actor", {})


@pytest.mark.asyncio
async def test_search_via_apify_normalizes(monkeypatch):
    f = LandcomFetcher(apify_api_key="x")

    async def fake_run(actor, actor_input):
        return [{"id": "p1", "price": 30000, "acres": 6, "city": "Tyler"}]

    monkeypatch.setattr(f, "apify_run_actor", fake_run)
    q = SearchQuery(area="Tyler", area_type="city")
    props = await f.search_landcom(q)
    assert len(props) == 1
    assert props[0].price_per_acre == 5000.0


# -- HTML parsing ----------------------------------------------------------
def test_parse_search_html_extracts_cards():
    f = LandcomFetcher(apify_api_key="x")
    html = """
    <html><body>
      <article>
        <span class="price">$60,000</span>
        <span class="acres">12 acres</span>
        <address>100 Ranch Rd</address>
        <a href="/property/abc/">view</a>
      </article>
    </body></html>
    """
    raw = f._parse_search_html(html)
    assert len(raw) == 1
    assert raw[0]["price"] == "$60,000"
    assert raw[0]["listing_url"].endswith("/property/abc/")


def test_parse_search_html_empty_returns_empty():
    f = LandcomFetcher(apify_api_key="x")
    assert f._parse_search_html("<html></html>") == []
