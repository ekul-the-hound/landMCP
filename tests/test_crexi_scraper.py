"""Unit tests for CrexiScraper. All network I/O is mocked."""

from __future__ import annotations

import asyncio
import time
from unittest.mock import AsyncMock, patch

import pytest

from models.commercial import CommercialProperty, CommercialPropertyDetail
from services.crexi_scraper import (
    CrexiScraper,
    RateLimitError,
    ScrapingError,
    ValidationError,
    _RateLimiter,
)


# -- sample HTML fixtures --------------------------------------------------
INDUSTRIAL_CARD = """
<article class="property-tile">
  <a href="/properties/12345/big-warehouse">Big Warehouse</a>
  <span class="property-price" data-price="2500000">$2,500,000</span>
  <span class="square-feet" data-size="50000">50,000 SF</span>
  <span class="address">100 Industrial Pkwy</span>
  <span class="city" data-city="Dallas">Dallas</span>
  <span class="state" data-state="TX">TX</span>
  <span class="cap-rate" data-cap-rate="6.5">6.5%</span>
  <span class="noi" data-noi="162500">$162,500</span>
  <span class="broker-name">Jane Broker</span>
  <span class="broker-phone" data-phone="555-0100">555-0100</span>
  <div data-lat="32.78" data-lon="-96.80"></div>
  This is a distribution facility.
</article>
"""

LAND_CARD = """
<article class="property-tile">
  <a href="/properties/77/raw-land">Raw Land</a>
  <span class="property-price" data-price="500000">$500,000</span>
  <span class="size">10 acres</span>
  <span class="address">County Rd 12</span>
  <span class="city">Tyler</span>
  <span class="state">TX</span>
</article>
"""

JSON_LD_PAGE = """
<html><head>
<script type="application/ld+json">
{"@type":"Product","name":"Office Tower","productID":"OFC-9",
 "offers":{"price":"4000000"},
 "floorSize":{"value":"80000"},
 "address":{"streetAddress":"1 Main St","addressLocality":"Austin","addressRegion":"TX","postalCode":"78701"},
 "geo":{"latitude":"30.27","longitude":"-97.74"},
 "url":"https://www.crexi.com/properties/OFC-9/office-tower",
 "yearBuilt":"1998"}
</script></head>
<body>This is a medical office building.</body></html>
"""

DETAIL_PAGE = """
<html><body>
<div data-testid="description">Fully renovated cross-dock facility.</div>
<span class="annual-taxes">$45,000</span>
<span class="zoning">M-1</span>
<span class="flood-zone">Zone X</span>
<span class="parking-spaces">120</span>
<span class="loading-docks">24</span>
<span class="ceiling-height">32</span>
<span class="power-capacity">2000A 480V 3-phase</span>
<span class="rail-access">available</span>
</body></html>
"""

SEARCH_PAGE = f"<html><body>{INDUSTRIAL_CARD}{INDUSTRIAL_CARD}</body></html>"


# -- init ------------------------------------------------------------------
def test_init_defaults():
    s = CrexiScraper()
    assert s._rate._max == 5
    assert s._sem._value == 2


# -- normalization: industrial card ---------------------------------------
def test_normalize_industrial_card():
    s = CrexiScraper()
    prop = s.normalize_raw_listing(INDUSTRIAL_CARD, property_type="industrial")
    assert isinstance(prop, CommercialProperty)
    assert prop.property_id == "12345"
    assert prop.price == 2500000.0
    assert prop.square_feet == 50000.0
    assert prop.price_per_sf == 50.0  # 2,500,000 / 50,000
    assert prop.cap_rate == 6.5
    assert prop.noi == 162500.0
    assert prop.property_type == "industrial"
    assert prop.sub_type == "distribution"
    assert prop.city == "Dallas"
    assert prop.state == "TX"
    assert prop.lat == 32.78 and prop.lon == -96.80
    assert prop.broker_name == "Jane Broker"


def test_normalize_computes_price_per_sf():
    s = CrexiScraper()
    prop = s.normalize_raw_listing(INDUSTRIAL_CARD, property_type="industrial")
    assert prop.price_per_sf == round(prop.price / prop.square_feet, 2)


# -- normalization: land uses acres ---------------------------------------
def test_normalize_land_card_uses_acres():
    s = CrexiScraper()
    prop = s.normalize_raw_listing(LAND_CARD, property_type="land")
    assert prop.property_id == "77"
    assert prop.acres == 10.0
    assert prop.price_per_acre == 50000.0  # 500,000 / 10
    assert prop.property_type == "land"


# -- normalization: JSON-LD extraction ------------------------------------
def test_normalize_from_json_ld():
    s = CrexiScraper()
    prop = s.normalize_raw_listing(JSON_LD_PAGE, property_type="office")
    assert prop.property_id == "OFC-9"
    assert prop.price == 4000000.0
    assert prop.square_feet == 80000.0
    assert prop.city == "Austin"
    assert prop.zip_code == "78701"
    assert prop.year_built == 1998
    assert prop.sub_type == "medical"


# -- normalization: missing identifier raises -----------------------------
def test_normalize_missing_id_raises():
    s = CrexiScraper()
    with pytest.raises(ValidationError):
        s.normalize_raw_listing("<div>no id, no url</div>", property_type="office")


# -- normalization: graceful on missing optional fields -------------------
def test_normalize_handles_missing_fields():
    s = CrexiScraper()
    html = '<a href="/properties/abc/x"></a><span class="property-price">$100</span>'
    prop = s.normalize_raw_listing(html, property_type="industrial")
    assert prop.property_id == "abc"
    assert prop.square_feet is None
    assert prop.price_per_sf is None
    assert prop.cap_rate is None


# -- detail normalization --------------------------------------------------
def test_normalize_details():
    s = CrexiScraper()
    base = s.normalize_raw_listing(INDUSTRIAL_CARD, property_type="industrial")
    detail = s.normalize_raw_details(DETAIL_PAGE, base)
    assert isinstance(detail, CommercialPropertyDetail)
    # extended fields
    assert "cross-dock" in (detail.description or "")
    assert detail.annual_taxes == 45000.0
    assert detail.zoning == "M-1"
    assert detail.flood_zone == "Zone X"
    assert detail.parking_spaces == 120
    assert detail.loading_docks == 24
    assert detail.ceiling_height == 32.0
    assert detail.power_capacity == "2000A 480V 3-phase"
    assert detail.rail_access is True
    # base fields preserved
    assert detail.property_id == base.property_id
    assert detail.price_per_sf == base.price_per_sf


# -- card extraction -------------------------------------------------------
def test_extract_listing_cards():
    cards = CrexiScraper._extract_listing_cards(SEARCH_PAGE)
    assert len(cards) == 2


def test_extract_listing_cards_empty():
    assert CrexiScraper._extract_listing_cards("<html><body></body></html>") == []


# -- URL building ----------------------------------------------------------
def test_build_search_url_industrial():
    url = CrexiScraper._build_search_url(
        "industrial", "Dallas, TX", min_sf=10000, max_sf=100000, max_price=5000000
    )
    assert "type=industrial" in url
    assert "location=Dallas" in url
    assert "min_square_feet=10000" in url
    assert "max_square_feet=100000" in url
    assert "max_price=5000000" in url


def test_build_search_url_land_uses_acres():
    url = CrexiScraper._build_search_url(
        "land", "Tyler", min_acres=5, max_acres=50, max_price=1000000
    )
    assert "type=land" in url
    assert "min_acres=5" in url
    assert "max_acres=50" in url


def test_build_search_url_pagination():
    url = CrexiScraper._build_search_url("office", "Austin", page=3)
    assert "page=3" in url


# -- id-from-url helper ----------------------------------------------------
def test_id_from_url():
    assert CrexiScraper._id_from_url("/properties/9988/some-name") == "9988"
    assert CrexiScraper._id_from_url("https://www.crexi.com/properties/X1/y") == "X1"
    assert CrexiScraper._id_from_url("") is None


# -- coercion helpers ------------------------------------------------------
def test_to_float_strips_formatting():
    assert CrexiScraper._to_float("$2,500,000") == 2500000.0
    assert CrexiScraper._to_float("50,000 SF") == 50000.0
    assert CrexiScraper._to_float("6.5%") == 6.5
    assert CrexiScraper._to_float(None) is None
    assert CrexiScraper._to_float("n/a") is None


def test_to_bool():
    assert CrexiScraper._to_bool("available") is True
    assert CrexiScraper._to_bool("no") is False
    assert CrexiScraper._to_bool(None) is None


# -- async: search workflow (mocked HTTP) ---------------------------------
@pytest.mark.asyncio
async def test_search_industrial_mocked():
    s = CrexiScraper(jitter=False)
    with patch.object(s, "_http_get", new=AsyncMock(side_effect=[SEARCH_PAGE, ""])):
        props = await s.search_industrial(
            "Dallas, TX", min_sf=10000, max_sf=100000, max_price=5000000
        )
    assert len(props) == 2
    assert all(p.property_type == "industrial" for p in props)


@pytest.mark.asyncio
async def test_search_land_mocked():
    s = CrexiScraper(jitter=False)
    page = f"<html>{LAND_CARD}</html>"
    with patch.object(s, "_http_get", new=AsyncMock(side_effect=[page, ""])):
        props = await s.search_land("Tyler", min_acres=1, max_acres=50, max_price=1000000)
    assert len(props) == 1
    assert props[0].acres == 10.0


@pytest.mark.asyncio
async def test_search_retail_uses_retail_type():
    s = CrexiScraper(jitter=False)
    captured = {}

    async def fake_get(url):
        captured["url"] = url
        return ""  # empty page ends pagination immediately

    with patch.object(s, "_http_get", new=fake_get):
        props = await s.search_retail("Dallas", min_sf=2000, max_sf=20000, max_price=1500000)
    assert props == []
    assert "type=retail" in captured["url"]


@pytest.mark.asyncio
async def test_get_property_details_mocked():
    s = CrexiScraper(jitter=False)
    # detail page also carries a card so the base normalizes
    page = INDUSTRIAL_CARD + DETAIL_PAGE
    with patch.object(s, "_http_get", new=AsyncMock(return_value=page)):
        detail = await s.get_property_details(
            "https://www.crexi.com/properties/12345/big-warehouse"
        )
    assert isinstance(detail, CommercialPropertyDetail)
    assert detail.loading_docks == 24


# -- async: retry on ScrapingError ----------------------------------------
@pytest.mark.asyncio
async def test_with_retry_succeeds_after_failures():
    s = CrexiScraper(jitter=False)
    calls = {"n": 0}

    async def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise ScrapingError("boom")
        return "ok"

    with patch("asyncio.sleep", new=AsyncMock()):
        result = await s._with_retry(flaky, what="test")
    assert result == "ok"
    assert calls["n"] == 3


@pytest.mark.asyncio
async def test_with_retry_exhausts_and_raises():
    s = CrexiScraper(jitter=False)

    async def always_fail():
        raise ScrapingError("nope")

    with patch("asyncio.sleep", new=AsyncMock()):
        with pytest.raises(ScrapingError):
            await s._with_retry(always_fail, what="test")


# -- async: HTTP error handling -------------------------------------------
@pytest.mark.asyncio
async def test_http_get_429_raises_ratelimit():
    s = CrexiScraper(jitter=False)

    class FakeResp:
        status = 429

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def text(self):
            return ""

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        def get(self, *a, **k):
            return FakeResp()

    with patch("aiohttp.ClientSession", return_value=FakeSession()):
        with pytest.raises(RateLimitError):
            await s._http_get("https://www.crexi.com/properties?x=1")


# -- rate limiter ----------------------------------------------------------
@pytest.mark.asyncio
async def test_rate_limiter_blocks_when_exceeded():
    limiter = _RateLimiter(max_calls=2, period=0.3)
    start = time.monotonic()
    await limiter.acquire()
    await limiter.acquire()
    await limiter.acquire()  # third must wait for the window
    elapsed = time.monotonic() - start
    assert elapsed >= 0.25
