"""Crexi.com commercial-real-estate scraper service.

Scrapes Crexi.com directly with ``aiohttp`` + ``BeautifulSoup`` — no API key is
required (a free Crexi.com signup lets a human view listings; the scraper reads
the public listing/search pages). It mirrors the conventions of
:class:`services.landcom_fetcher.LandcomFetcher`:

* retry-with-backoff (3 attempts, 1s/2s/4s delays),
* a sliding-window rate limit (default **5 requests/minute**),
* a concurrency semaphore plus a small random delay between requests,
* structlog logging of every request (with timing), parse error and success,
* normalization of raw HTML into the Pydantic ``CommercialProperty`` /
  ``CommercialPropertyDetail`` models from :mod:`models.commercial`.

Crexi serves a lot of its listing data through client-side AJAX. The selectors
below are best-effort against the server-rendered markup and the embedded
``application/ld+json`` / ``__NEXT_DATA__`` blobs Crexi ships in the page. When a
page is fully AJAX-rendered, a headless browser (selenium/playwright) would be
required; the scraper logs that case rather than silently returning nothing, and
:meth:`CrexiScraper.fetch_rendered_html` is provided as the seam to plug one in.
"""

from __future__ import annotations

import asyncio
import json
import random
import time
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional, TypeVar
from urllib.parse import urlencode

import aiohttp
import structlog
from bs4 import BeautifulSoup
from pydantic import ValidationError as PydanticValidationError

from models.commercial import CommercialProperty, CommercialPropertyDetail

logger = structlog.get_logger(__name__)

T = TypeVar("T")

CREXI_BASE = "https://www.crexi.com"
DEFAULT_MAX_REQUESTS_PER_MIN = 5
DEFAULT_CONCURRENCY = 2
RETRY_DELAYS = (1.0, 2.0, 4.0)  # seconds; len == max attempts
MIN_JITTER, MAX_JITTER = 0.5, 2.0  # random delay between requests (seconds)
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)


# --------------------------------------------------------------------------
# Exceptions
# --------------------------------------------------------------------------
class CrexiError(Exception):
    """Base error for the Crexi scraper."""


class ScrapingError(CrexiError):
    """HTTP failure or HTML parse failure."""


class RateLimitError(CrexiError):
    """Crexi returned a rate-limit signal (HTTP 429) or our limiter blocked."""


class ValidationError(CrexiError):
    """Raw data could not be coerced into a commercial model / missing fields."""


# --------------------------------------------------------------------------
# Rate limiter (sliding window) — same shape as the Land.com fetcher's.
# --------------------------------------------------------------------------
class _RateLimiter:
    """At most ``max_calls`` acquisitions per ``period`` seconds."""

    def __init__(self, max_calls: int, period: float = 60.0) -> None:
        self._max = max_calls
        self._period = period
        self._calls: List[float] = []
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            now = time.monotonic()
            self._calls = [t for t in self._calls if now - t < self._period]
            if len(self._calls) >= self._max:
                wait = self._period - (now - self._calls[0])
                logger.info("crexi_rate_limit_wait", seconds=round(wait, 2))
                await asyncio.sleep(max(wait, 0))
                now = time.monotonic()
                self._calls = [t for t in self._calls if now - t < self._period]
            self._calls.append(now)


# --------------------------------------------------------------------------
# Scraper
# --------------------------------------------------------------------------
class CrexiScraper:
    """Scrapes Crexi.com commercial listings into commercial models."""

    def __init__(
        self,
        proxy_url: Optional[str] = None,
        max_requests_per_min: int = DEFAULT_MAX_REQUESTS_PER_MIN,
        concurrency: int = DEFAULT_CONCURRENCY,
        user_agent: str = DEFAULT_USER_AGENT,
        jitter: bool = True,
    ) -> None:
        self.proxy_url = proxy_url
        self.user_agent = user_agent
        self._jitter = jitter
        self._rate = _RateLimiter(max_requests_per_min)
        self._sem = asyncio.Semaphore(concurrency)
        logger.info(
            "crexi_scraper_initialized",
            rpm=max_requests_per_min,
            concurrency=concurrency,
            proxy=bool(proxy_url),
        )

    # ----------------------------------------------------------------- HTTP
    async def _http_get(self, url: str) -> str:
        """GET ``url`` honoring the rate limit, semaphore and jitter.

        Raises:
            RateLimitError: on HTTP 429.
            ScrapingError: on any other non-200 status or transport error.
        """
        await self._rate.acquire()
        async with self._sem:
            if self._jitter:
                await asyncio.sleep(random.uniform(MIN_JITTER, MAX_JITTER))
            start = time.monotonic()
            timeout = aiohttp.ClientTimeout(total=30)
            try:
                async with aiohttp.ClientSession(timeout=timeout) as session:
                    async with session.get(
                        url,
                        proxy=self.proxy_url,
                        headers={
                            "User-Agent": self.user_agent,
                            "Accept": "text/html,application/xhtml+xml",
                        },
                    ) as resp:
                        if resp.status == 429:
                            logger.warning("crexi_rate_limited", url=url)
                            raise RateLimitError(f"HTTP 429 for {url}")
                        if resp.status != 200:
                            raise ScrapingError(f"HTTP {resp.status} for {url}")
                        html = await resp.text()
            except aiohttp.ClientError as exc:
                raise ScrapingError(f"HTTP request failed for {url}: {exc}") from exc
            logger.info(
                "crexi_http_get",
                url=url,
                bytes=len(html),
                elapsed=round(time.monotonic() - start, 3),
            )
            return html

    async def fetch_rendered_html(self, url: str) -> str:
        """Seam for a headless-browser fetch when a page is AJAX-only.

        The default implementation just delegates to :meth:`_http_get`. If a
        deployment needs JS rendering, override/extend this with selenium or
        playwright. Kept separate so callers can opt into the heavier path.
        """
        return await self._http_get(url)

    # ---------------------------------------------------------------- retry
    async def _with_retry(
        self, coro_factory: Callable[[], Awaitable[T]], what: str
    ) -> T:
        """Run ``coro_factory()`` with up to ``len(RETRY_DELAYS)`` attempts.

        Retries on :class:`ScrapingError` and :class:`RateLimitError`; the last
        exception is re-raised once attempts are exhausted.
        """
        last_exc: Optional[Exception] = None
        for attempt, delay in enumerate(RETRY_DELAYS, start=1):
            try:
                return await coro_factory()
            except (ScrapingError, RateLimitError) as exc:
                last_exc = exc
                if attempt < len(RETRY_DELAYS):
                    logger.warning(
                        "crexi_retry",
                        op=what,
                        attempt=attempt,
                        wait=delay,
                        error=str(exc),
                    )
                    await asyncio.sleep(delay)
                else:
                    logger.error("crexi_retry_exhausted", op=what, attempts=attempt)
        assert last_exc is not None
        raise last_exc

    # ------------------------------------------------------------ URL build
    @staticmethod
    def _build_search_url(
        property_type: str,
        area: str,
        *,
        min_sf: Optional[float] = None,
        max_sf: Optional[float] = None,
        min_acres: Optional[float] = None,
        max_acres: Optional[float] = None,
        max_price: Optional[float] = None,
        page: int = 1,
    ) -> str:
        """Build a Crexi properties search URL.

        Crexi's public search lives at ``/properties`` with query params. The
        exact param names drift; these are the stable, widely-used ones.
        """
        params: Dict[str, Any] = {"type": property_type}
        if area:
            params["location"] = area
        if min_sf is not None:
            params["min_square_feet"] = int(min_sf)
        if max_sf is not None:
            params["max_square_feet"] = int(max_sf)
        if min_acres is not None:
            params["min_acres"] = min_acres
        if max_acres is not None:
            params["max_acres"] = max_acres
        if max_price is not None:
            params["max_price"] = int(max_price)
        if page > 1:
            params["page"] = page
        return f"{CREXI_BASE}/properties?{urlencode(params)}"

    # ------------------------------------------------------------ searches
    async def search_industrial(
        self,
        area: str,
        min_sf: float,
        max_sf: float,
        max_price: float,
    ) -> List[CommercialProperty]:
        """Search Crexi for industrial / warehouse properties.

        Args:
            area: Location string (city, "City, ST", county, or ZIP).
            min_sf: Minimum building square footage.
            max_sf: Maximum building square footage.
            max_price: Maximum asking price (USD).

        Returns:
            A list of normalized :class:`CommercialProperty` (property_type
            ``"industrial"``). Listings that fail to normalize are skipped.
        """
        return await self._search(
            "industrial", area, min_sf=min_sf, max_sf=max_sf, max_price=max_price
        )

    async def search_office(
        self,
        area: str,
        min_sf: float,
        max_sf: float,
        max_price: float,
    ) -> List[CommercialProperty]:
        """Search Crexi for office properties (property_type ``"office"``)."""
        return await self._search(
            "office", area, min_sf=min_sf, max_sf=max_sf, max_price=max_price
        )

    async def search_land(
        self,
        area: str,
        min_acres: float,
        max_acres: float,
        max_price: float,
    ) -> List[CommercialProperty]:
        """Search Crexi for land parcels (property_type ``"land"``).

        Land is measured in acres rather than square feet; ``acres`` and
        ``price_per_acre`` are populated on the returned models.
        """
        return await self._search(
            "land",
            area,
            min_acres=min_acres,
            max_acres=max_acres,
            max_price=max_price,
        )

    async def _search(
        self,
        property_type: str,
        area: str,
        *,
        min_sf: Optional[float] = None,
        max_sf: Optional[float] = None,
        min_acres: Optional[float] = None,
        max_acres: Optional[float] = None,
        max_price: Optional[float] = None,
        max_pages: int = 10,
    ) -> List[CommercialProperty]:
        """Shared paginated search across property types."""
        all_props: List[CommercialProperty] = []
        for page in range(1, max_pages + 1):
            url = self._build_search_url(
                property_type,
                area,
                min_sf=min_sf,
                max_sf=max_sf,
                min_acres=min_acres,
                max_acres=max_acres,
                max_price=max_price,
                page=page,
            )
            html = await self._with_retry(
                lambda u=url: self._http_get(u), what=f"crexi_search_{property_type}_p{page}"
            )
            cards = self._extract_listing_cards(html)
            if not cards:
                logger.info(
                    "crexi_search_page_empty", type=property_type, page=page
                )
                break
            for card_html in cards:
                try:
                    prop = self.normalize_raw_listing(
                        card_html, property_type=property_type
                    )
                    all_props.append(prop)
                except ValidationError as exc:
                    logger.warning("crexi_normalize_skip", error=str(exc))
                    continue
        logger.info(
            "crexi_search_done", type=property_type, count=len(all_props)
        )
        return all_props

    async def get_property_details(
        self, property_url: str
    ) -> CommercialPropertyDetail:
        """Fetch a full Crexi property page and parse the detailed fields.

        Args:
            property_url: Absolute Crexi listing URL.

        Returns:
            A :class:`CommercialPropertyDetail` with as many extended fields
            populated as the page exposes (the rest default to None).
        """
        html = await self._with_retry(
            lambda: self._http_get(property_url), what="crexi_details"
        )
        base = self.normalize_raw_listing(html, listing_url=property_url)
        return self.normalize_raw_details(html, base)

    # --------------------------------------------------------- HTML parsing
    @staticmethod
    def _extract_listing_cards(html: str) -> List[str]:
        """Split a search-results page into per-listing HTML fragments.

        Crexi card markup drifts, so several selectors are tried. Returns the
        outer HTML of each card; an empty list means nothing matched (likely an
        AJAX-only render, which the caller logs).
        """
        soup = BeautifulSoup(html, "html.parser")
        selectors = (
            "[data-testid='property-tile']",
            "crexi-property-tile",
            ".property-tile",
            "[data-cy='propertyCard']",
            "article.property-card",
            "a[href*='/properties/']",
        )
        for sel in selectors:
            cards = soup.select(sel)
            if cards:
                return [str(c) for c in cards]
        return []

    @staticmethod
    def _extract_embedded_json(soup: BeautifulSoup) -> Optional[Dict[str, Any]]:
        """Pull a listing object from a JSON blob embedded in the page.

        Tries ``application/ld+json`` (schema.org) and Next.js ``__NEXT_DATA__``.
        Best-effort and defensive: returns None if nothing parseable is found.
        """
        # schema.org JSON-LD
        for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
            text = (script.string or script.get_text() or "").strip()
            if not text:
                continue
            try:
                obj = json.loads(text)
            except (ValueError, TypeError):
                continue
            if isinstance(obj, list):
                obj = next((o for o in obj if isinstance(o, dict)), None)
            if isinstance(obj, dict) and (
                obj.get("@type") in {"Product", "Place", "RealEstateListing"}
                or obj.get("offers")
                or obj.get("price")
            ):
                return obj
        # Next.js data island
        nxt = soup.find("script", attrs={"id": "__NEXT_DATA__"})
        if nxt is not None:
            text = (nxt.string or nxt.get_text() or "").strip()
            try:
                return json.loads(text)
            except (ValueError, TypeError):
                return None
        return None

    def normalize_raw_listing(
        self,
        raw_html: str,
        property_type: Optional[str] = None,
        listing_url: Optional[str] = None,
    ) -> CommercialProperty:
        """Convert a Crexi listing-card (or detail-page) HTML to a model.

        Extracts price, square footage / acreage, address, city, state, lat/lon,
        cap rate, NOI and broker info, computing ``price_per_sf`` (or
        ``price_per_acre`` for land) when possible. Missing fields are handled
        gracefully; only a missing identifier+url or missing price raises.

        Args:
            raw_html: Outer HTML of a single listing card or a full detail page.
            property_type: Override/seed the property_type ("industrial", ...).
            listing_url: Override URL (used when scraping a detail page).

        Raises:
            ValidationError: when the listing has neither an id nor a URL, or
                the result fails model validation.
        """
        soup = BeautifulSoup(raw_html, "html.parser")
        embedded = self._extract_embedded_json(soup)

        data: Dict[str, Any] = {}
        if embedded:
            data.update(self._fields_from_json(embedded))
        # HTML selectors override/fill gaps left by JSON.
        data.update(self._fields_from_html(soup))

        if listing_url:
            data["listing_url"] = listing_url
        if property_type:
            data["property_type"] = property_type

        # Derive id from URL when not otherwise present.
        url = data.get("listing_url") or ""
        pid = data.get("property_id") or self._id_from_url(url)
        if not pid:
            raise ValidationError(f"Listing missing id and url: {raw_html[:120]!r}")

        price = self._to_float(data.get("price")) or 0.0
        sqft = self._to_float(data.get("square_feet"))
        acres = self._to_float(data.get("acres"))

        ptype = data.get("property_type") or "commercial"
        sub_type = data.get("sub_type") or self._infer_sub_type(ptype, soup)

        # For land, the HTML "size" field is acreage, not square footage; the
        # land schema is measured in acres, so move it across.
        if ptype == "land" and acres is None and sqft is not None:
            acres, sqft = sqft, None

        # Compute the appropriate per-unit price.
        ppsf = self._to_float(data.get("price_per_sf"))
        if ppsf is None and price and sqft:
            ppsf = round(price / sqft, 2)
        ppa = self._to_float(data.get("price_per_acre"))
        if ppa is None and price and acres:
            ppa = round(price / acres, 2)

        model_data = {
            "property_id": str(pid),
            "price": price,
            "listing_url": url or f"{CREXI_BASE}/properties/{pid}",
            "square_feet": sqft,
            "price_per_sf": ppsf,
            "acres": acres,
            "price_per_acre": ppa,
            "cap_rate": self._to_float(data.get("cap_rate")),
            "noi": self._to_float(data.get("noi")),
            "year_built": self._to_int(data.get("year_built")),
            "address": self._str_or_none(data.get("address")),
            "city": self._str_or_none(data.get("city")),
            "state": self._str_or_none(data.get("state")),
            "zip_code": self._str_or_none(data.get("zip_code")),
            "lat": self._to_signed_float(data.get("lat")),
            "lon": self._to_signed_float(data.get("lon")),
            "broker_name": self._str_or_none(data.get("broker_name")),
            "broker_phone": self._str_or_none(data.get("broker_phone")),
            "property_type": ptype,
            "sub_type": sub_type,
            "title": self._str_or_none(data.get("title")),
            "status": self._str_or_none(data.get("status")),
            "images": data.get("images") or [],
            "source": "crexi",
            "found_date": datetime.now(timezone.utc),
        }
        try:
            return CommercialProperty(**model_data)
        except PydanticValidationError as exc:
            raise ValidationError(f"Listing normalization failed: {exc}") from exc

    def normalize_raw_details(
        self, raw_html: str, base_property: CommercialProperty
    ) -> CommercialPropertyDetail:
        """Convert a Crexi detail-page HTML into a detail model.

        Starts from an already-normalized ``base_property`` (lite fields) and
        layers on the extended disclosure / physical-plant fields scraped from
        the detail page. Missing fields default to None.
        """
        soup = BeautifulSoup(raw_html, "html.parser")

        def sel_text(*selectors: str) -> Optional[str]:
            for s in selectors:
                el = soup.select_one(s)
                if el is not None:
                    txt = el.get_text(strip=True)
                    if txt:
                        return txt
            return None

        description = sel_text(
            "[data-testid='description']", ".property-description", ".description"
        )
        rail = sel_text(".rail-access", "[data-feature='rail']")

        extended = {
            "description": description,
            "tax_assessment": self._to_float(
                sel_text(".tax-assessment", "[data-field='taxAssessment']")
            ),
            "annual_taxes": self._to_float(
                sel_text(".annual-taxes", "[data-field='annualTaxes']")
            ),
            "utility_costs": self._to_float(sel_text(".utility-costs")),
            "insurance_costs": self._to_float(sel_text(".insurance-costs")),
            "maintenance_costs": self._to_float(sel_text(".maintenance-costs")),
            "recent_renovations": sel_text(".renovations", ".recent-renovations"),
            "environmental_issues": sel_text(".environmental"),
            "easements": self._list_or_none(sel_text(".easements")),
            "flood_zone": sel_text(".flood-zone", "[data-field='floodZone']"),
            "zoning": sel_text(".zoning", "[data-field='zoning']"),
            "parking_spaces": self._to_int(sel_text(".parking-spaces", ".parking")),
            "loading_docks": self._to_int(
                sel_text(".loading-docks", "[data-field='loadingDocks']")
            ),
            "ceiling_height": self._to_float(
                sel_text(".ceiling-height", ".clear-height")
            ),
            "power_capacity": sel_text(".power-capacity", ".power"),
            "rail_access": self._to_bool(rail) if rail is not None else None,
        }

        merged = {**base_property.model_dump(), **{
            k: v for k, v in extended.items() if v is not None
        }}
        try:
            detail = CommercialPropertyDetail(**merged)
        except PydanticValidationError as exc:
            raise ValidationError(f"Detail normalization failed: {exc}") from exc
        logger.info("crexi_details_parsed", property_id=detail.property_id)
        return detail

    # --------------------------------------------------- field extraction
    def _fields_from_json(self, obj: Dict[str, Any]) -> Dict[str, Any]:
        """Pull listing fields out of a JSON-LD / Next.js object (best-effort)."""
        out: Dict[str, Any] = {}
        offers = obj.get("offers") if isinstance(obj.get("offers"), dict) else {}
        out["price"] = obj.get("price") or offers.get("price")
        out["title"] = obj.get("name") or obj.get("title")
        out["square_feet"] = (
            obj.get("floorSize", {}).get("value")
            if isinstance(obj.get("floorSize"), dict)
            else obj.get("squareFeet")
        )
        addr = obj.get("address")
        if isinstance(addr, dict):
            out["address"] = addr.get("streetAddress")
            out["city"] = addr.get("addressLocality")
            out["state"] = addr.get("addressRegion")
            out["zip_code"] = addr.get("postalCode")
        elif isinstance(addr, str):
            out["address"] = addr
        geo = obj.get("geo")
        if isinstance(geo, dict):
            out["lat"] = geo.get("latitude")
            out["lon"] = geo.get("longitude")
        out["listing_url"] = obj.get("url")
        out["year_built"] = obj.get("yearBuilt")
        out["property_id"] = obj.get("productID") or obj.get("sku") or obj.get("@id")
        return {k: v for k, v in out.items() if v is not None}

    def _fields_from_html(self, soup: BeautifulSoup) -> Dict[str, Any]:
        """Pull listing fields out of the rendered HTML via CSS selectors."""

        def attr_or_text(selectors: str, *attrs: str) -> Optional[str]:
            el = soup.select_one(selectors)
            if el is None:
                return None
            for a in attrs:
                if el.has_attr(a):
                    return el[a]
            txt = el.get_text(strip=True)
            return txt or None

        out: Dict[str, Any] = {
            "price": attr_or_text(".property-price, [data-price]", "data-price"),
            "square_feet": attr_or_text(".square-feet, .size, [data-size]", "data-size"),
            "address": attr_or_text(".address, .property-address"),
            "city": attr_or_text(".city, [data-city]", "data-city"),
            "state": attr_or_text(".state, [data-state]", "data-state"),
            "cap_rate": attr_or_text(".cap-rate, [data-cap-rate]", "data-cap-rate"),
            "noi": attr_or_text(".noi, [data-noi]", "data-noi"),
            "broker_name": attr_or_text(".broker-name, .broker"),
            "broker_phone": attr_or_text(".broker-phone, [data-phone]", "data-phone"),
            "year_built": attr_or_text(".year-built, [data-year-built]", "data-year-built"),
        }
        # lat/lon from data attributes or a map embed
        latlon_el = soup.select_one("[data-lat], [data-lon], [data-latitude]")
        if latlon_el is not None:
            out["lat"] = latlon_el.get("data-lat") or latlon_el.get("data-latitude")
            out["lon"] = latlon_el.get("data-lon") or latlon_el.get("data-longitude")
        link = soup.select_one("a[href*='/properties/']")
        if link is not None and link.has_attr("href"):
            href = link["href"]
            out["listing_url"] = href if href.startswith("http") else CREXI_BASE + href
        # images
        imgs = [
            img["src"]
            for img in soup.select("img[src]")
            if "crexi" in (img.get("src") or "")
        ]
        if imgs:
            out["images"] = imgs
        return {k: v for k, v in out.items() if v is not None}

    @staticmethod
    def _infer_sub_type(property_type: str, soup: BeautifulSoup) -> Optional[str]:
        """Infer a sub_type from page text for industrial/office listings."""
        text = soup.get_text(" ", strip=True).lower()
        if property_type == "industrial":
            for key in ("distribution", "warehouse", "flex"):
                if key in text:
                    return key
        elif property_type == "office":
            if "medical" in text:
                return "medical"
            if "mixed" in text:
                return "mixed"
            if "office" in text:
                return "office_building"
        return None

    @staticmethod
    def _id_from_url(url: str) -> Optional[str]:
        """Extract a Crexi listing id from a ``/properties/<id>/...`` URL."""
        if not url:
            return None
        parts = [p for p in url.split("/") if p]
        for i, p in enumerate(parts):
            if p == "properties" and i + 1 < len(parts):
                return parts[i + 1]
        return parts[-1] if parts else None

    # -------------------------------------------------------- coercion utils
    @staticmethod
    def _to_float(value: Any) -> Optional[float]:
        if value is None:
            return None
        if isinstance(value, (int, float)):
            return float(value)
        cleaned = "".join(c for c in str(value) if c.isdigit() or c == ".")
        # guard against strings with multiple dots ("1.2.3")
        if cleaned.count(".") > 1:
            cleaned = cleaned.replace(".", "", cleaned.count(".") - 1)
        try:
            return float(cleaned) if cleaned else None
        except ValueError:
            return None

    @staticmethod
    def _to_signed_float(value: Any) -> Optional[float]:
        """Like _to_float but preserves a leading minus sign.

        Needed for coordinates (a longitude of -96.8 must not become 96.8) and
        any other field that can legitimately be negative.
        """
        if value is None:
            return None
        if isinstance(value, (int, float)):
            return float(value)
        s = str(value).strip()
        neg = s.startswith("-")
        cleaned = "".join(c for c in s if c.isdigit() or c == ".")
        if cleaned.count(".") > 1:
            cleaned = cleaned.replace(".", "", cleaned.count(".") - 1)
        if not cleaned:
            return None
        try:
            f = float(cleaned)
            return -f if neg else f
        except ValueError:
            return None

    @staticmethod
    def _to_int(value: Any) -> Optional[int]:
        f = CrexiScraper._to_float(value)
        return int(f) if f is not None else None

    @staticmethod
    def _to_bool(value: Any) -> Optional[bool]:
        if value is None:
            return None
        if isinstance(value, bool):
            return value
        s = str(value).strip().lower()
        if s in {"true", "1", "yes", "y", "available", "rail served"}:
            return True
        if s in {"false", "0", "no", "n", "none", ""}:
            return False
        return None

    @staticmethod
    def _str_or_none(value: Any) -> Optional[str]:
        if value is None:
            return None
        s = str(value).strip()
        return s or None

    @staticmethod
    def _list_or_none(value: Any) -> Optional[List[str]]:
        if value is None:
            return None
        if isinstance(value, list):
            return [str(v).strip() for v in value if str(v).strip()]
        parts = [p.strip() for p in str(value).split(",") if p.strip()]
        return parts or None
