"""Shared scaffolding for the site scrapers.

The Crexi, LoopNet and CoStar scrapers were built independently and ended up
sharing a large amount of near-identical machinery: a sliding-window rate
limiter, an ``aiohttp`` GET with jitter + 429 handling, a 3-attempt retry with
backoff, a pile of string-coercion helpers, and (for the two listing sites) the
JSON-LD / HTML field-extraction helpers. This module factors all of that out.

Layout:

* :class:`ScraperError` and its subclasses — the shared exception hierarchy.
  Each scraper module keeps its own site-specific base alias (``CrexiError``,
  ``LoopNetError``, ``CostarError``) as a subclass of ``ScraperError`` and
  re-exports ``ScrapingError`` / ``RateLimitError`` / ``ValidationError`` so the
  existing ``from services.x import RateLimitError`` imports keep working.
* :class:`RateLimiter` — sliding-window limiter.
* :class:`BaseScraper` — HTTP/retry/coercion/parse helpers shared by every
  scraper. Subclasses set ``base_url``, ``log_prefix`` and ``source_name`` and
  add their site-specific URL building, selectors and normalization.

Subclasses are free to override any piece (CoStar, for instance, overrides
``_get_session``/``_http_get`` to add a persistent authenticated session).
"""

from __future__ import annotations

import asyncio
import json
import random
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional, TypeVar

import aiohttp
import structlog
from bs4 import BeautifulSoup

logger = structlog.get_logger(__name__)

T = TypeVar("T")

# Shared tuning knobs. Individual scrapers override via __init__ args.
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
class ScraperError(Exception):
    """Base error for all scrapers."""


class ScrapingError(ScraperError):
    """HTTP failure or HTML parse failure."""


class RateLimitError(ScraperError):
    """A site returned a rate-limit signal (HTTP 429) or our limiter blocked."""


class AuthenticationError(ScraperError):
    """Login was required and failed (used by scrapers that authenticate)."""


class ValidationError(ScraperError):
    """Raw data could not be coerced into a model / required fields missing."""


# --------------------------------------------------------------------------
# Rate limiter (sliding window)
# --------------------------------------------------------------------------
class RateLimiter:
    """At most ``max_calls`` acquisitions per ``period`` seconds.

    ``log_prefix`` namespaces the structlog event emitted when a caller has to
    wait, so each site's logs stay distinguishable (e.g. ``crexi_rate_limit_wait``).
    """

    def __init__(
        self, max_calls: int, period: float = 60.0, log_prefix: str = "scraper"
    ) -> None:
        self._max = max_calls
        self._period = period
        self._log_prefix = log_prefix
        self._calls: List[float] = []
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            now = time.monotonic()
            self._calls = [t for t in self._calls if now - t < self._period]
            if len(self._calls) >= self._max:
                wait = self._period - (now - self._calls[0])
                logger.info(f"{self._log_prefix}_rate_limit_wait", seconds=round(wait, 2))
                await asyncio.sleep(max(wait, 0))
                now = time.monotonic()
                self._calls = [t for t in self._calls if now - t < self._period]
            self._calls.append(now)


# Backwards-compatible alias: the scrapers historically used a private
# ``_RateLimiter`` name, and some tests import it. Keep both pointing here.
_RateLimiter = RateLimiter


# --------------------------------------------------------------------------
# Base scraper
# --------------------------------------------------------------------------
class BaseScraper:
    """HTTP, retry, coercion and parse helpers shared by every site scraper.

    Subclasses set the class attributes ``base_url``, ``log_prefix`` and
    ``source_name`` and implement their own URL building / selectors /
    normalization on top of these helpers.
    """

    base_url: str = ""
    log_prefix: str = "scraper"
    source_name: str = "scraper"

    def __init__(
        self,
        proxy_url: Optional[str] = None,
        max_requests_per_min: int = 5,
        concurrency: int = DEFAULT_CONCURRENCY,
        user_agent: str = DEFAULT_USER_AGENT,
        jitter: bool = True,
    ) -> None:
        self.proxy_url = proxy_url
        self.user_agent = user_agent
        self._jitter = jitter
        self._rate = RateLimiter(
            max_requests_per_min, log_prefix=self.log_prefix
        )
        self._sem = asyncio.Semaphore(concurrency)
        logger.info(
            f"{self.log_prefix}_scraper_initialized",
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
                            logger.warning(f"{self.log_prefix}_rate_limited", url=url)
                            raise RateLimitError(f"HTTP 429 for {url}")
                        if resp.status != 200:
                            raise ScrapingError(f"HTTP {resp.status} for {url}")
                        html = await resp.text()
            except aiohttp.ClientError as exc:
                raise ScrapingError(f"HTTP request failed for {url}: {exc}") from exc
            logger.info(
                f"{self.log_prefix}_http_get",
                url=url,
                bytes=len(html),
                elapsed=round(time.monotonic() - start, 3),
            )
            return html

    async def fetch_rendered_html(self, url: str) -> str:
        """Seam for a headless-browser fetch when a page is AJAX-only.

        Default delegates to :meth:`_http_get`. Override with selenium or
        playwright if JS rendering is needed for a deployment.
        """
        return await self._http_get(url)

    # ---------------------------------------------------------------- retry
    async def _with_retry(
        self, coro_factory: Callable[[], Awaitable[T]], what: str
    ) -> T:
        """Run ``coro_factory()`` with up to ``len(RETRY_DELAYS)`` attempts.

        Retries on :class:`ScrapingError` and :class:`RateLimitError`. Other
        exceptions (e.g. :class:`AuthenticationError`) propagate immediately.
        The last transient exception is re-raised once attempts are exhausted.
        """
        last_exc: Optional[Exception] = None
        for attempt, delay in enumerate(RETRY_DELAYS, start=1):
            try:
                return await coro_factory()
            except (ScrapingError, RateLimitError) as exc:
                last_exc = exc
                if attempt < len(RETRY_DELAYS):
                    logger.warning(
                        f"{self.log_prefix}_retry",
                        op=what,
                        attempt=attempt,
                        wait=delay,
                        error=str(exc),
                    )
                    await asyncio.sleep(delay)
                else:
                    logger.error(
                        f"{self.log_prefix}_retry_exhausted", op=what, attempts=attempt
                    )
        assert last_exc is not None
        raise last_exc

    # --------------------------------------------------- embedded JSON parse
    @staticmethod
    def _extract_embedded_json(soup: BeautifulSoup) -> Optional[Dict[str, Any]]:
        """Pull a listing object from a JSON blob embedded in the page.

        Tries ``application/ld+json`` (schema.org) and Next.js ``__NEXT_DATA__``.
        Best-effort and defensive: returns None if nothing parseable is found.
        """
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
                obj.get("@type")
                in {"Product", "Place", "RealEstateListing", "Offer"}
                or obj.get("offers")
                or obj.get("price")
            ):
                return obj
        nxt = soup.find("script", attrs={"id": "__NEXT_DATA__"})
        if nxt is not None:
            text = (nxt.string or nxt.get_text() or "").strip()
            try:
                return json.loads(text)
            except (ValueError, TypeError):
                return None
        return None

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

    # -------------------------------------------------------- coercion utils
    @staticmethod
    def _to_float(value: Any) -> Optional[float]:
        if value is None:
            return None
        if isinstance(value, (int, float)):
            return float(value)
        cleaned = "".join(c for c in str(value) if c.isdigit() or c == ".")
        if cleaned.count(".") > 1:
            cleaned = cleaned.replace(".", "", cleaned.count(".") - 1)
        try:
            return float(cleaned) if cleaned else None
        except ValueError:
            return None

    @staticmethod
    def _to_signed_float(value: Any) -> Optional[float]:
        """Like _to_float but preserves a leading minus sign (for coordinates)."""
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

    @classmethod
    def _to_int(cls, value: Any) -> Optional[int]:
        f = cls._to_float(value)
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

    @staticmethod
    def _id_from_url(url: str, segment: str) -> Optional[str]:
        """Extract an id following ``/{segment}/`` in a URL path.

        e.g. ``_id_from_url('/properties/123/x', 'properties') -> '123'``. Falls
        back to the last path segment. ``segment`` match is case-insensitive.
        """
        if not url:
            return None
        parts = [p for p in url.split("/") if p]
        for i, p in enumerate(parts):
            if p.lower() == segment.lower() and i + 1 < len(parts):
                return parts[i + 1]
        return parts[-1] if parts else None


# --------------------------------------------------------------------------
# Base listing scraper (Crexi / LoopNet share all of this)
# --------------------------------------------------------------------------
from datetime import datetime, timezone  # noqa: E402  (kept local to this section)

from pydantic import ValidationError as PydanticValidationError  # noqa: E402

from models.commercial import (  # noqa: E402
    CommercialProperty,
    CommercialPropertyDetail,
)


class BaseListingScraper(BaseScraper):
    """Shared normalization for listing sites that yield CommercialProperty.

    Crexi and LoopNet differ only in: their ``base_url``; the URL path segment
    that precedes a listing id (``id_url_segment``); the CSS selectors used to
    pull fields, listing cards and detail fields; and the image-host substring
    used to filter listing images. Everything else — JSON-LD extraction, the
    field-merge logic, per-unit price computation, land acreage handling and
    model construction — lives here.

    Subclasses set the class attributes below and the selector maps.
    """

    id_url_segment: str = "properties"
    image_host: str = ""  # substring an <img src> must contain to be kept

    # Selector strings for _fields_from_html. Each value is a CSS selector list;
    # the attribute tuple (if any) names data-* attributes to prefer over text.
    html_field_selectors: Dict[str, Any] = {}
    # Selectors tried in order to split a search page into listing cards.
    card_selectors: tuple = ()
    # Selectors for normalize_raw_details, mapping detail field -> selector list.
    detail_selectors: Dict[str, Any] = {}

    # ------------------------------------------------------------ id helper
    def _listing_id_from_url(self, url: str) -> Optional[str]:
        return self._id_from_url(url, self.id_url_segment)

    # ------------------------------------------------------------ cards
    def _extract_listing_cards(self, html: str) -> List[str]:
        """Split a search-results page into per-listing HTML fragments."""
        soup = BeautifulSoup(html, "html.parser")
        for sel in self.card_selectors:
            cards = soup.select(sel)
            if cards:
                return [str(c) for c in cards]
        return []

    # ------------------------------------------------------------ JSON fields
    def _fields_from_json(self, obj: Dict[str, Any]) -> Dict[str, Any]:
        """Pull listing fields out of a JSON-LD object (best-effort)."""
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

    # ------------------------------------------------------------ HTML fields
    def _fields_from_html(self, soup: BeautifulSoup) -> Dict[str, Any]:
        """Pull listing fields out of rendered HTML via the subclass selectors."""

        def attr_or_text(selectors: str, *attrs: str) -> Optional[str]:
            el = soup.select_one(selectors)
            if el is None:
                return None
            for a in attrs:
                if el.has_attr(a):
                    return el[a]
            txt = el.get_text(strip=True)
            return txt or None

        out: Dict[str, Any] = {}
        for field, spec in self.html_field_selectors.items():
            if isinstance(spec, tuple):
                selector, attrs = spec[0], spec[1:]
            else:
                selector, attrs = spec, ()
            val = attr_or_text(selector, *attrs)
            if val is not None:
                out[field] = val

        # lat/lon from data attributes or a map embed
        latlon_el = soup.select_one(
            "[data-latitude], [data-lat], [data-lon], [data-longitude]"
        )
        if latlon_el is not None:
            out["lat"] = (
                latlon_el.get("data-latitude") or latlon_el.get("data-lat")
            )
            out["lon"] = (
                latlon_el.get("data-longitude") or latlon_el.get("data-lon")
            )

        link = soup.select_one(f"a[href*='/{self.id_url_segment}/']")
        if link is not None and link.has_attr("href"):
            href = link["href"]
            out["listing_url"] = (
                href if href.startswith("http") else self.base_url + href
            )

        if self.image_host:
            imgs = [
                img["src"]
                for img in soup.select("img[src]")
                if self.image_host in (img.get("src") or "")
            ]
            if imgs:
                out["images"] = imgs
        return {k: v for k, v in out.items() if v is not None}

    # ------------------------------------------------------------ normalize
    def normalize_raw_listing(
        self,
        raw_html: str,
        property_type: Optional[str] = None,
        listing_url: Optional[str] = None,
    ) -> CommercialProperty:
        """Convert a listing-card (or detail-page) HTML to a CommercialProperty.

        Extracts price, square footage / acreage, address, city, state, lat/lon,
        cap rate, NOI and broker info, computing ``price_per_sf`` (or
        ``price_per_acre`` for land) when possible. Missing fields are handled
        gracefully; only a missing identifier+url or missing price raises.

        Raises:
            ValidationError: when the listing has neither an id nor a URL, or the
                result fails model validation.
        """
        soup = BeautifulSoup(raw_html, "html.parser")
        embedded = self._extract_embedded_json(soup)

        data: Dict[str, Any] = {}
        if embedded:
            data.update(self._fields_from_json(embedded))
        data.update(self._fields_from_html(soup))

        if listing_url:
            data["listing_url"] = listing_url
        if property_type:
            data["property_type"] = property_type

        url = data.get("listing_url") or ""
        pid = data.get("property_id") or self._listing_id_from_url(url)
        if not pid:
            raise ValidationError(f"Listing missing id and url: {raw_html[:120]!r}")

        price = self._to_float(data.get("price")) or 0.0
        sqft = self._to_float(data.get("square_feet"))
        acres = self._to_float(data.get("acres"))

        ptype = data.get("property_type") or "commercial"
        sub_type = data.get("sub_type") or self._infer_sub_type(ptype, soup)

        # For land, the size field is acreage, not square footage.
        if ptype == "land" and acres is None and sqft is not None:
            acres, sqft = sqft, None

        ppsf = self._to_float(data.get("price_per_sf"))
        if ppsf is None and price and sqft:
            ppsf = round(price / sqft, 2)
        ppa = self._to_float(data.get("price_per_acre"))
        if ppa is None and price and acres:
            ppa = round(price / acres, 2)

        model_data = {
            "property_id": str(pid),
            "price": price,
            "listing_url": url or f"{self.base_url}/{self.id_url_segment}/{pid}",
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
            "source": self.source_name,
            "found_date": datetime.now(timezone.utc),
        }
        try:
            return CommercialProperty(**model_data)
        except PydanticValidationError as exc:
            raise ValidationError(f"Listing normalization failed: {exc}") from exc

    def normalize_raw_details(
        self, raw_html: str, base_property: CommercialProperty
    ) -> CommercialPropertyDetail:
        """Convert a detail-page HTML into a CommercialPropertyDetail.

        Starts from an already-normalized ``base_property`` (lite fields) and
        layers on the extended disclosure / physical-plant fields scraped from
        the detail page using the subclass's ``detail_selectors``. Missing
        fields default to None.
        """
        soup = BeautifulSoup(raw_html, "html.parser")

        def sel_text(selectors: List[str]) -> Optional[str]:
            for s in selectors:
                el = soup.select_one(s)
                if el is not None:
                    txt = el.get_text(strip=True)
                    if txt:
                        return txt
            return None

        sels = self.detail_selectors
        rail = sel_text(sels.get("rail_access", []))
        extended = {
            "description": sel_text(sels.get("description", [])),
            "tax_assessment": self._to_float(sel_text(sels.get("tax_assessment", []))),
            "annual_taxes": self._to_float(sel_text(sels.get("annual_taxes", []))),
            "utility_costs": self._to_float(sel_text(sels.get("utility_costs", []))),
            "insurance_costs": self._to_float(sel_text(sels.get("insurance_costs", []))),
            "maintenance_costs": self._to_float(
                sel_text(sels.get("maintenance_costs", []))
            ),
            "recent_renovations": sel_text(sels.get("recent_renovations", [])),
            "environmental_issues": sel_text(sels.get("environmental_issues", [])),
            "easements": self._list_or_none(sel_text(sels.get("easements", []))),
            "flood_zone": sel_text(sels.get("flood_zone", [])),
            "zoning": sel_text(sels.get("zoning", [])),
            "parking_spaces": self._to_int(sel_text(sels.get("parking_spaces", []))),
            "loading_docks": self._to_int(sel_text(sels.get("loading_docks", []))),
            "ceiling_height": self._to_float(sel_text(sels.get("ceiling_height", []))),
            "power_capacity": sel_text(sels.get("power_capacity", [])),
            "rail_access": self._to_bool(rail) if rail is not None else None,
        }

        merged = {
            **base_property.model_dump(),
            **{k: v for k, v in extended.items() if v is not None},
        }
        try:
            detail = CommercialPropertyDetail(**merged)
        except PydanticValidationError as exc:
            raise ValidationError(f"Detail normalization failed: {exc}") from exc
        logger.info(f"{self.log_prefix}_details_parsed", property_id=detail.property_id)
        return detail
