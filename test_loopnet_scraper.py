"""Unit tests for LoopNetScraper. All network I/O is mocked."""

from __future__ import annotations

import time
from unittest.mock import AsyncMock, patch

import pytest

from models.commercial import CommercialProperty, CommercialPropertyDetail
from services.loopnet_scraper import (
    LoopNetScraper,
    RateLimitError,
    ScrapingError,
    ValidationError,
    _RateLimiter,
)


# -- sample HTML fixtures (LoopNet-flavored selectors) ---------------------
INDUSTRIAL_CARD = """
<article class="placard">
  <a href="/Listing/98765/warehouse-dallas">Warehouse</a>
  <span class="listing-price" data-listing-price="3200000">$3,200,000</span>
  <span class="sqft" data-size="64000">64,000 SF</span>
  <span class="street-address">200 Logistics Blvd</span>
  <span class="city" data-city="Dallas">Dallas</span>
  <span class="state" data-state="TX">TX</span>
  <span class="cap-rate-info" data-cap-rate="7.0">7.0%</span>
  <span class="noi-info" data-noi="224000">$224,000</span>
  <span class="broker-name">John Agent</span>
  <span class="broker-phone" data-phone="555-0200">555-0200</span>
  <div data-latitude="32.78" data-longitude="-96.80"></div>
  A regional distribution center.
</article>
"""

LAND_CARD = """
<article class="placard">
  <a href="/Listing/333/ranch-land">Ranch Land</a>
  <span class="listing-price" data-listing-price="750000">$750,000</span>
  <span class="property-size">25 acres</span>
  <span class="street-address">FM 1234</span>
  <span class="city">Lufkin</span>
  <span class="state">TX</span>
</article>
"""

JSON_LD_PAGE = """
<html><head>
<script type="application/ld+json">
{"@type":"Product","name":"Pro Office","productID":"LN-55",
 "offers":{"price":"5200000"},
 "floorSize":{"value":"90000"},
 "address":{"streetAddress":"5 Center Dr","addressLocality":"Houston","addressRegion":"TX","postalCode":"77002"},
 "geo":{"latitude":"29.76","longitude":"-95.37"},
 "url":"https://www.loopnet.com/Listing/LN-55/pro-office",
 "yearBuilt":"2005"}
</script></head>
<body>Class A office building with mixed use.</body></html>
"""

DETAIL_PAGE = """
<html><body>
<div class="description-text">Recently renovated bulk warehouse.</div>
<span class="taxes-info">$60,000</span>
<span class="zoning-info">I-2</span>
<span class="flood-zone">Zone AE</span>
<span class="parking-info">85</span>
<span class="loading-docks">30</span>
<span class="ceiling-height">36</span>
<span class="power-info">3000A 480V</span>
<span class="rail-access">available</span>
</body></html>
"""

SEARCH_PAGE = f"<html><body>{INDUSTRIAL_CARD}{INDUSTRIAL_CARD}{INDUSTRIAL_CARD}</body></html>"


# -- init ------------------------------------------------------------------
def test_init_defaults():
    s = LoopNetScraper()
    assert s._rate._max == 5
    assert s._sem._value == 2


# -- normalization: industrial card ---------------------------------------
def test_normalize_industrial_card():
    s = LoopNetScraper()
    prop = s.normalize_raw_listing(INDUSTRIAL_CARD, property_type="industrial")
    assert isinstance(prop, CommercialProperty)
    assert prop.property_id == "98765"
    assert prop.price == 3200000.0
    assert prop.square_feet == 64000.0
    assert prop.price_per_sf == 50.0  # 3,200,000 / 64,000
    assert prop.cap_rate == 7.0
    assert prop.noi == 224000.0
    assert prop.property_type == "industrial"
    assert prop.sub_type == "distribution"
    assert prop.city == "Dallas"
    assert prop.state == "TX"
    assert prop.lat == 32.78 and prop.lon == -96.80  # signed
    assert prop.broker_name == "John Agent"
    assert prop.source == "loopnet"


def test_normalize_computes_price_per_sf():
    s = LoopNetScraper()
    prop = s.normalize_raw_listing(INDUSTRIAL_CARD, property_type="industrial")
    assert prop.price_per_sf == round(prop.price / prop.square_feet, 2)


# -- normalization: land uses acres ---------------------------------------
def test_normalize_land_card_uses_acres():
    s = LoopNetScraper()
    prop = s.normalize_raw_listing(LAND_CARD, property_type="land")
    assert prop.property_id == "333"
    assert prop.acres == 25.0
    assert prop.price_per_acre == 30000.0  # 750,000 / 25
    assert prop.square_feet is None
    assert prop.property_type == "land"


# -- normalization: JSON-LD extraction ------------------------------------
def test_normalize_from_json_ld():
    s = LoopNetScraper()
    prop = s.normalize_raw_listing(JSON_LD_PAGE, property_type="office")
    assert prop.property_id == "LN-55"
    assert prop.price == 5200000.0
    assert prop.square_feet == 90000.0
    assert prop.city == "Houston"
    assert prop.zip_code == "77002"
    assert prop.year_built == 2005
    assert prop.sub_type == "mixed"


# -- normalization: missing identifier raises -----------------------------
def test_normalize_missing_id_raises():
    s = LoopNetScraper()
    with pytest.raises(ValidationError):
        s.normalize_raw_listing("<div>nothing here</div>", property_type="office")


# -- normalization: graceful on missing optional fields -------------------
def test_normalize_handles_missing_fields():
    s = LoopNetScraper()
    html = '<a href="/Listing/xyz/x"></a><span class="listing-price">$100</span>'
    prop = s.normalize_raw_listing(html, property_type="industrial")
    assert prop.property_id == "xyz"
    assert prop.square_feet is None
    assert prop.price_per_sf is None
    assert prop.cap_rate is None


# -- detail normalization --------------------------------------------------
def test_normalize_details():
    s = LoopNetScraper()
    base = s.normalize_raw_listing(INDUSTRIAL_CARD, property_type="industrial")
    detail = s.normalize_raw_details(DETAIL_PAGE, base)
    assert isinstance(detail, CommercialPropertyDetail)
    assert "renovated" in (detail.description or "")
    assert detail.annual_taxes == 60000.0
    assert detail.zoning == "I-2"
    assert detail.flood_zone == "Zone AE"
    assert detail.parking_spaces == 85
    assert detail.loading_docks == 30
    assert detail.ceiling_height == 36.0
    assert detail.power_capacity == "3000A 480V"
    assert detail.rail_access is True
    # base fields preserved
    assert detail.property_id == base.property_id
    assert detail.price_per_sf == base.price_per_sf


# -- card extraction -------------------------------------------------------
def test_extract_listing_cards():
    cards = LoopNetScraper._extract_listing_cards(SEARCH_PAGE)
    assert len(cards) == 3


def test_extract_listing_cards_empty():
    assert LoopNetScraper._extract_listing_cards("<html><body></body></html>") == []


# -- URL building (path-based) --------------------------------------------
def test_build_search_url_industrial():
    url = LoopNetScraper._build_search_url(
        "industrial", "Dallas, TX", min_sf=10000, max_sf=100000, max_price=5000000
    )
    assert "/search/industrial-properties/dallas-tx/" in url
    assert "min-square-feet=10000" in url
    assert "max-square-feet=100000" in url
    assert "max-price=5000000" in url


def test_build_search_url_office_pagination():
    url = LoopNetScraper._build_search_url("office", "Austin TX", page=2)
    assert "/search/office-properties/austin-tx/2/" in url


def test_build_search_url_land():
    url = LoopNetScraper._build_search_url("land", "Tyler", max_price=1000000)
    assert "/search/land-properties/tyler/" in url
    assert "max-price=1000000" in url


def test_slugify_location():
    assert LoopNetScraper._slugify_location("Dallas, TX") == "dallas-tx"
    assert LoopNetScraper._slugify_location("San Antonio, TX") == "san-antonio-tx"


# -- id-from-url helper ----------------------------------------------------
def test_id_from_url():
    assert LoopNetScraper._id_from_url("/Listing/4321/some-name") == "4321"
    assert (
        LoopNetScraper._id_from_url("https://www.loopnet.com/Listing/A9/y") == "A9"
    )
    assert LoopNetScraper._id_from_url("") is None


# -- coercion helpers ------------------------------------------------------
def test_to_float_strips_formatting():
    assert LoopNetScraper._to_float("$3,200,000") == 3200000.0
    assert LoopNetScraper._to_float("64,000 SF") == 64000.0
    assert LoopNetScraper._to_float("7.0%") == 7.0
    assert LoopNetScraper._to_float(None) is None


def test_to_signed_float_preserves_minus():
    assert LoopNetScraper._to_signed_float("-96.80") == -96.80
    assert LoopNetScraper._to_signed_float("29.76") == 29.76
    assert LoopNetScraper._to_signed_float(None) is None


# -- async: search_commercial + wrappers (mocked HTTP) --------------------
@pytest.mark.asyncio
async def test_search_commercial_mocked():
    s = LoopNetScraper(jitter=False)
    with patch.object(s, "_http_get", new=AsyncMock(side_effect=[SEARCH_PAGE, ""])):
        props = await s.search_commercial(
            "Dallas, TX", "industrial", min_sf=10000, max_sf=100000, max_price=5000000
        )
    assert len(props) == 3
    assert all(p.property_type == "industrial" for p in props)


@pytest.mark.asyncio
async def test_search_industrial_wrapper():
    s = LoopNetScraper(jitter=False)
    with patch.object(
        s, "search_commercial", new=AsyncMock(return_value=[])
    ) as mock_sc:
        await s.search_industrial("Dallas", 1000, 50000, 2000000)
    mock_sc.assert_awaited_once_with("Dallas", "industrial", 1000, 50000, 2000000)


@pytest.mark.asyncio
async def test_search_office_wrapper():
    s = LoopNetScraper(jitter=False)
    with patch.object(
        s, "search_commercial", new=AsyncMock(return_value=[])
    ) as mock_sc:
        await s.search_office("Austin", 2000, 60000, 3000000)
    mock_sc.assert_awaited_once_with("Austin", "office", 2000, 60000, 3000000)


@pytest.mark.asyncio
async def test_get_property_details_mocked():
    s = LoopNetScraper(jitter=False)
    page = INDUSTRIAL_CARD + DETAIL_PAGE
    with patch.object(s, "_http_get", new=AsyncMock(return_value=page)):
        detail = await s.get_property_details(
            "https://www.loopnet.com/Listing/98765/warehouse-dallas"
        )
    assert isinstance(detail, CommercialPropertyDetail)
    assert detail.loading_docks == 30


# -- async: retry ----------------------------------------------------------
@pytest.mark.asyncio
async def test_with_retry_succeeds_after_failures():
    s = LoopNetScraper(jitter=False)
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
    s = LoopNetScraper(jitter=False)

    async def always_fail():
        raise ScrapingError("nope")

    with patch("asyncio.sleep", new=AsyncMock()):
        with pytest.raises(ScrapingError):
            await s._with_retry(always_fail, what="test")


# -- async: HTTP 429 -> RateLimitError ------------------------------------
@pytest.mark.asyncio
async def test_http_get_429_raises_ratelimit():
    s = LoopNetScraper(jitter=False)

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
            await s._http_get("https://www.loopnet.com/search/x")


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
