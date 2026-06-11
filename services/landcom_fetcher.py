"""Land.com data fetcher service.

Two data sources, auto-selected from environment:

* **Apify** (preferred) — runs a Land.com scraper actor via the Apify async
  client. Used when ``APIFY_API_KEY`` is set.
* **Direct scraping** (fallback) — aiohttp + BeautifulSoup against land.com,
  with optional proxy. Used when no Apify key is present.

The service applies retry-with-backoff, a token rate limit (<=10 req/min),
and a concurrency semaphore. All raw payloads are normalized into the
Pydantic ``Property`` / ``PropertyDetails`` models.
"""

from __future__ import annotations

import asyncio
import os
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode

import aiohttp
import structlog
from bs4 import BeautifulSoup
from pydantic import ValidationError as PydanticValidationError

from models.property import (
    Attachment,
    BrokerMedia,
    LandStarAward,
    MediaLinks,
    Phones,
    PriceHistoryEntry,
    Property,
    PropertyDetails,
    PropertyFull,
    SearchQuery,
    SocialMedia,
)

logger = structlog.get_logger(__name__)

# Apify actors known to scrape Land.com.
APIFY_ACTORS = (
    "zen-studio/land-com-scraper-pro",
    "easyapi/land-com-listing-scraper",
)

LANDCOM_BASE = "https://www.land.com"
DEFAULT_MAX_REQUESTS_PER_MIN = 10
DEFAULT_CONCURRENCY = 4
RETRY_DELAYS = (1.0, 2.0, 4.0)  # seconds; len == max attempts


# --------------------------------------------------------------------------
# Exceptions
# --------------------------------------------------------------------------
class FetcherError(Exception):
    """Base error for the fetcher service."""


class ApifyAPIError(FetcherError):
    """Apify API failure: invalid key, rate limited, actor failure."""


class ScrapingError(FetcherError):
    """Direct-scraping failure: HTTP error or HTML parse failure."""


class PropertyValidationError(FetcherError):
    """Raw data could not be coerced into a Property model."""


# --------------------------------------------------------------------------
# Rate limiter
# --------------------------------------------------------------------------
class _RateLimiter:
    """Simple sliding-window limiter: at most ``max_calls`` per ``period`` s."""

    def __init__(self, max_calls: int, period: float = 60.0) -> None:
        self._max = max_calls
        self._period = period
        self._calls: List[float] = []
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            now = time.monotonic()
            # Drop timestamps outside the window.
            self._calls = [t for t in self._calls if now - t < self._period]
            if len(self._calls) >= self._max:
                wait = self._period - (now - self._calls[0])
                logger.info("rate_limit_wait", seconds=round(wait, 2))
                await asyncio.sleep(max(wait, 0))
                now = time.monotonic()
                self._calls = [t for t in self._calls if now - t < self._period]
            self._calls.append(now)


# --------------------------------------------------------------------------
# Fetcher
# --------------------------------------------------------------------------
class LandcomFetcher:
    """Fetches Land.com listings via Apify or direct scraping."""

    def __init__(
        self,
        apify_api_key: Optional[str] = None,
        proxy_url: Optional[str] = None,
        max_requests_per_min: int = DEFAULT_MAX_REQUESTS_PER_MIN,
        concurrency: int = DEFAULT_CONCURRENCY,
    ) -> None:
        self.apify_api_key = apify_api_key or os.getenv("APIFY_API_KEY") or None
        self.proxy_url = proxy_url or os.getenv("PROXY_URL") or None
        self.source = "apify" if self.apify_api_key else "scrape"
        self._rate = _RateLimiter(max_requests_per_min)
        self._sem = asyncio.Semaphore(concurrency)
        # Lazily-created Apify async client.
        self._apify_client: Any = None
        logger.info(
            "fetcher_initialized", source=self.source, proxy=bool(self.proxy_url)
        )

    # -- Apify ------------------------------------------------------------
    def _get_apify_client(self) -> Any:
        if self._apify_client is None:
            try:
                from apify_client import ApifyClientAsync
            except ImportError as exc:  # pragma: no cover
                raise ApifyAPIError("apify-client not installed") from exc
            self._apify_client = ApifyClientAsync(token=self.apify_api_key)
        return self._apify_client

    async def apify_run_actor(
        self, actor_name: str, actor_input: Dict[str, Any]
    ) -> List[Dict[str, Any]]:
        """Run an Apify actor and return its dataset items.

        Raises:
            ApifyAPIError: if the run fails or returns no dataset.
        """
        client = self._get_apify_client()
        start = time.monotonic()
        try:
            run = await client.actor(actor_name).call(run_input=actor_input)
        except Exception as exc:
            logger.error("apify_call_failed", actor=actor_name, error=str(exc))
            raise ApifyAPIError(f"Apify actor '{actor_name}' failed: {exc}") from exc

        if not run or "defaultDatasetId" not in run:
            raise ApifyAPIError(f"Apify actor '{actor_name}' returned no dataset")

        dataset_id = run["defaultDatasetId"]
        try:
            page = await client.dataset(dataset_id).list_items()
            items = page.items
        except Exception as exc:
            logger.error("apify_dataset_failed", dataset=dataset_id, error=str(exc))
            raise ApifyAPIError(f"Failed reading dataset {dataset_id}: {exc}") from exc

        logger.info(
            "apify_actor_done",
            actor=actor_name,
            items=len(items),
            elapsed=round(time.monotonic() - start, 3),
        )
        return items

    @staticmethod
    def _build_actor_input(query: SearchQuery) -> Dict[str, Any]:
        return {
            "area": query.area,
            "minAcres": query.min_acres,
            "maxAcres": query.max_acres,
            "maxPrice": query.max_price,
            "minPrice": query.min_price,
            "propertyTypes": query.property_types or [],
        }

    # -- Retry wrapper ----------------------------------------------------
    async def _with_retry(self, coro_factory, what: str):
        """Run ``coro_factory()`` with up to len(RETRY_DELAYS) attempts."""
        last_exc: Optional[Exception] = None
        for attempt, delay in enumerate(RETRY_DELAYS, start=1):
            try:
                return await coro_factory()
            except (ApifyAPIError, ScrapingError) as exc:
                last_exc = exc
                if attempt < len(RETRY_DELAYS):
                    logger.warning(
                        "retry", op=what, attempt=attempt, wait=delay, error=str(exc)
                    )
                    await asyncio.sleep(delay)
                else:
                    logger.error("retry_exhausted", op=what, attempts=attempt)
        assert last_exc is not None
        raise last_exc

    # -- Direct scraping --------------------------------------------------
    @staticmethod
    def _build_search_url(query: SearchQuery, page: int = 1) -> str:
        params: Dict[str, Any] = {}
        if query.min_acres is not None:
            params["lot_size_min"] = query.min_acres
        if query.max_acres is not None:
            params["lot_size_max"] = query.max_acres
        if query.max_price is not None:
            params["price_max"] = int(query.max_price)
        if query.min_price is not None:
            params["price_min"] = int(query.min_price)
        if page > 1:
            params["page"] = page
        area_slug = query.area.strip().replace(" ", "-").replace(",", "").lower()
        qs = f"?{urlencode(params)}" if params else ""
        return f"{LANDCOM_BASE}/forsale/{area_slug}/{qs}"

    async def _http_get(self, url: str) -> str:
        await self._rate.acquire()
        async with self._sem:
            start = time.monotonic()
            timeout = aiohttp.ClientTimeout(total=30)
            try:
                async with aiohttp.ClientSession(timeout=timeout) as session:
                    async with session.get(
                        url,
                        proxy=self.proxy_url,
                        headers={"User-Agent": "Mozilla/5.0 (landcom-mcp)"},
                    ) as resp:
                        if resp.status != 200:
                            raise ScrapingError(
                                f"HTTP {resp.status} for {url}"
                            )
                        html = await resp.text()
            except aiohttp.ClientError as exc:
                raise ScrapingError(f"HTTP request failed for {url}: {exc}") from exc
            logger.info(
                "http_get", url=url, elapsed=round(time.monotonic() - start, 3)
            )
            return html

    def _parse_search_html(self, html: str) -> List[Dict[str, Any]]:
        """Extract raw listing dicts from a search-results page.

        Land.com markup changes over time; selectors are best-effort and
        wrapped so a single bad card doesn't abort the whole parse.
        """
        soup = BeautifulSoup(html, "html.parser")
        cards = soup.select("[data-testid='property-card'], .placard, article")
        raw: List[Dict[str, Any]] = []
        for card in cards:
            try:
                price = self._text_or_none(card.select_one(".price, [data-price]"))
                acres = self._text_or_none(card.select_one(".acres, [data-acres]"))
                addr = self._text_or_none(card.select_one(".address, address"))
                link_el = card.select_one("a[href]")
                url = link_el["href"] if link_el else ""
                if url and url.startswith("/"):
                    url = LANDCOM_BASE + url
                raw.append(
                    {
                        "price": price,
                        "acres": acres,
                        "address": addr,
                        "listing_url": url,
                    }
                )
            except Exception as exc:  # one bad card shouldn't kill the batch
                logger.warning("card_parse_failed", error=str(exc))
                continue
        if not raw:
            logger.warning("no_cards_parsed")
        return raw

    @staticmethod
    def _text_or_none(el) -> Optional[str]:
        return el.get_text(strip=True) if el is not None else None

    # -- Public API -------------------------------------------------------
    async def search_landcom(self, query: SearchQuery) -> List[Property]:
        """Search Land.com and return normalized Property models.

        Uses Apify if available, else direct scraping. Collects all pages
        (direct scraping) up to a safety cap.
        """
        if self.source == "apify":
            return await self._search_via_apify(query)
        return await self._search_via_scrape(query)

    async def _search_via_apify(self, query: SearchQuery) -> List[Property]:
        actor_input = self._build_actor_input(query)
        last_err: Optional[Exception] = None
        for actor in APIFY_ACTORS:
            try:
                items = await self._with_retry(
                    lambda a=actor: self.apify_run_actor(a, actor_input),
                    what=f"apify:{actor}",
                )
                props = self._normalize_many(items, source="apify")
                logger.info("search_done", source="apify", count=len(props))
                return props
            except ApifyAPIError as exc:
                last_err = exc
                logger.warning("apify_actor_fallback", actor=actor, error=str(exc))
                continue
        raise ApifyAPIError(f"All Apify actors failed: {last_err}")

    async def _search_via_scrape(
        self, query: SearchQuery, max_pages: int = 20
    ) -> List[Property]:
        all_raw: List[Dict[str, Any]] = []
        for page in range(1, max_pages + 1):
            url = self._build_search_url(query, page)
            html = await self._with_retry(
                lambda u=url: self._http_get(u), what=f"scrape_page_{page}"
            )
            raw = self._parse_search_html(html)
            if not raw:
                break  # no more results
            all_raw.extend(raw)
        props = self._normalize_many(all_raw, source="scrape")
        logger.info("search_done", source="scrape", count=len(props))
        return props

    def _normalize_many(
        self, items: List[Dict[str, Any]], source: str
    ) -> List[Property]:
        out: List[Property] = []
        for raw in items:
            try:
                out.append(self.normalize_raw_property(raw, source))
            except PropertyValidationError as exc:
                logger.warning("normalize_skip", error=str(exc))
                continue
        return out

    def build_property_details(
        self, raw: Dict[str, Any], source: str = "json"
    ) -> PropertyDetails:
        """Build a full PropertyDetails from a raw JSON payload.

        Maps the complete Land.com schema (via the shared full-field mapper)
        plus the detail-only disclosure fields. Used when a structured JSON
        payload is available (e.g. Apify or an embedded detail-page blob).
        """
        core = self._build_core_fields(raw)
        extra = self._map_full_fields(raw)

        phones = extra.pop("_phones")
        media = extra.pop("_media")
        social = extra.pop("_social_media")
        broker_media = extra.pop("_broker_media")
        attachments = extra.pop("_attachments")
        price_history = extra.pop("_price_history")
        awards = extra.pop("_land_star_awards")

        data = {
            **core,
            **extra,
            "phones": Phones(**phones),
            "media": MediaLinks(**media),
            "social_media": SocialMedia(**social),
            "broker_media": BrokerMedia(**broker_media),
            "attachments": [Attachment(**a) for a in attachments],
            "price_history": [PriceHistoryEntry(**h) for h in price_history],
            "land_star_awards": [LandStarAward(**a) for a in awards],
            # detail-only disclosure fields
            "description": self._str_or_none(raw.get("description")),
            "tax_history": list(raw.get("tax_history") or raw.get("taxHistory") or []),
            "school_district": self._str_or_none(
                raw.get("school_district") or raw.get("schoolDistrict")
            ),
            "flood_zone": self._str_or_none(
                raw.get("flood_zone") or raw.get("floodZone")
            ),
            "easements": raw.get("easements"),
        }
        try:
            return PropertyDetails(**data)
        except PydanticValidationError as exc:
            raise PropertyValidationError(
                f"Detail build failed ({source}): {exc}"
            ) from exc

    async def get_property_details(self, property_id: str) -> PropertyDetails:
        """Fetch and parse the full detail page for a property.

        Returns the complete PropertyDetails schema. If the detail page exposes
        a structured JSON blob it is mapped in full; otherwise the HTML
        fallback fills the fields it can scrape and leaves the rest as None.
        """
        url = f"{LANDCOM_BASE}/property/{property_id}/"
        html = await self._with_retry(
            lambda: self._http_get(url), what="property_details"
        )
        soup = BeautifulSoup(html, "html.parser")

        # Best-effort: some detail pages embed the full listing JSON in a
        # <script type="application/json"> blob. If we find one with an id,
        # map it in full; otherwise fall back to scraping individual fields.
        embedded = self._extract_embedded_json(soup)
        if embedded and (embedded.get("id") or embedded.get("property_id")):
            embedded.setdefault("listing_url", url)
            embedded.setdefault("property_id", property_id)
            return self.build_property_details(embedded, source="detail-json")

        # HTML fallback (sparse): scrape what we can, rest defaults to None.
        description = self._text_or_none(
            soup.select_one(".description, [data-testid='description']")
        ) or ""
        school = self._text_or_none(soup.select_one(".school-district"))
        flood = self._text_or_none(soup.select_one(".flood-zone"))

        raw = {
            "property_id": property_id,
            "price": self._to_float(self._text_or_none(soup.select_one(".price"))) or 0.0,
            "acres": self._to_float(self._text_or_none(soup.select_one(".acres"))) or 0.0001,
            "lat": 0.0,
            "lon": 0.0,
            "address": self._text_or_none(soup.select_one("address")) or "",
            "listing_url": url,
            "description": description,
            "school_district": school,
            "flood_zone": flood,
        }
        return self.build_property_details(raw, source="detail-html")

    @staticmethod
    def _extract_embedded_json(soup: "BeautifulSoup") -> Optional[Dict[str, Any]]:
        """Try to pull a listing JSON object from a <script> blob.

        Best-effort and defensive: returns None if nothing parseable is found.
        """
        import json as _json

        for script in soup.find_all("script"):
            stype = (script.get("type") or "").lower()
            if stype not in ("application/json", "application/ld+json"):
                continue
            text = script.string or script.get_text() or ""
            text = text.strip()
            if not text:
                continue
            try:
                obj = _json.loads(text)
            except (ValueError, TypeError):
                continue
            # Accept a dict that looks like a listing (has an id/price).
            if isinstance(obj, dict) and (obj.get("id") or obj.get("price")):
                return obj
        return None

    def _build_core_fields(self, raw: Dict[str, Any]) -> Dict[str, Any]:
        """Build the lite-core field dict shared by lite and full normalizers.

        Raises PropertyValidationError on missing id or unusable acreage.
        """
        price = self._to_float(raw.get("price")) or 0.0
        acres = self._to_float(raw.get("acres"))
        if not acres or acres <= 0:
            acres = self._to_float(raw.get("lotSize")) or 0.0
        if acres <= 0:
            raise PropertyValidationError(
                f"Property has no usable acreage: {raw.get('listing_url') or raw}"
            )
        # Prefer the API's own pricePerAcre when present, else compute it.
        ppa = self._to_float(raw.get("pricePerAcre"))
        if ppa is None:
            ppa = round(price / acres, 2) if acres else 0.0

        lat = self._to_float(raw.get("lat") or raw.get("latitude")) or 0.0
        lon = self._to_float(raw.get("lon") or raw.get("longitude")) or 0.0

        property_id = str(
            raw.get("property_id") or raw.get("id") or raw.get("listing_url") or ""
        )
        if not property_id:
            raise PropertyValidationError("Property missing identifier")

        return {
            "property_id": property_id,
            "price": price,
            "acres": acres,
            "price_per_acre": ppa,
            "lat": lat,
            "lon": lon,
            "address": raw.get("address") or "",
            "city": raw.get("city") or "",
            "state": raw.get("state") or "",
            "zip_code": str(raw.get("zip_code") or raw.get("zip") or ""),
            "listing_url": raw.get("listing_url") or raw.get("url") or "",
            "broker_name": raw.get("broker_name")
            or raw.get("brokerName")
            or raw.get("broker")
            or "",
            "broker_phone": raw.get("broker_phone")
            or raw.get("brokerPhone")
            or raw.get("phone")
            or "",
            "amenities": raw.get("amenities") or [],
            "images": raw.get("images") or [],
            "boundary_polygon": raw.get("boundary_polygon"),
            "utilities": raw.get("utilities"),
            "zoning": raw.get("zoning"),
            "year_built": self._to_int(raw.get("year_built")),
            "lot_shape": raw.get("lot_shape"),
            "property_type": raw.get("property_type") or "residential_land",
            "found_date": datetime.now(timezone.utc),
            "area_name": raw.get("area_name"),
        }

    def normalize_raw_property(self, raw: Dict[str, Any], source: str) -> Property:
        """Convert a raw API/HTML dict into a (lite) Property model.

        Missing fields default gracefully; price_per_acre is computed when the
        payload doesn't supply it. Raises PropertyValidationError if the result
        can't validate. The lite tier now also carries the cheap extended
        fields (title, beds, status, etc.) when present in the payload.
        """
        core = self._build_core_fields(raw)

        # Layer in only the cheap "lite" extras that the Property model exposes.
        full_extra = self._map_full_fields(raw)
        lite_keys = {
            "title", "price_display", "short_price", "price_change_amount",
            "price_change_percentage", "acres_display", "beds", "baths",
            "half_baths", "home_sqft", "property_types", "property_type_bitmask",
            "status", "has_house", "listing_level", "county",
            "state_abbreviation", "zip", "lake", "region_name", "image_count",
            "has_video", "has_virtual_tour",
        }
        core.update({k: full_extra[k] for k in lite_keys if k in full_extra})

        try:
            return Property(**core)
        except PydanticValidationError as exc:
            raise PropertyValidationError(
                f"Normalization failed ({source}): {exc}"
            ) from exc

    async def geocode_address(
        self, address: str, city: str, state: str
    ) -> Tuple[float, float]:
        """Geocode an address to (lat, lon).

        Uses the free OSM Nominatim endpoint. On any failure returns (0.0, 0.0)
        rather than raising, so a missing geocode never blocks a fetch.
        """
        q = ", ".join(p for p in (address, city, state) if p)
        if not q:
            return (0.0, 0.0)
        url = "https://nominatim.openstreetmap.org/search?" + urlencode(
            {"q": q, "format": "json", "limit": 1}
        )
        try:
            await self._rate.acquire()
            timeout = aiohttp.ClientTimeout(total=15)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(
                    url, headers={"User-Agent": "landcom-mcp/0.1"}
                ) as resp:
                    if resp.status != 200:
                        logger.warning("geocode_http", status=resp.status, q=q)
                        return (0.0, 0.0)
                    data = await resp.json()
            if data:
                return (float(data[0]["lat"]), float(data[0]["lon"]))
        except Exception as exc:
            logger.warning("geocode_failed", q=q, error=str(exc))
        return (0.0, 0.0)

    # -- small parse helpers ---------------------------------------------
    @staticmethod
    def _to_float(value: Any) -> Optional[float]:
        if value is None:
            return None
        if isinstance(value, (int, float)):
            return float(value)
        cleaned = "".join(c for c in str(value) if c.isdigit() or c == ".")
        try:
            return float(cleaned) if cleaned else None
        except ValueError:
            return None

    @staticmethod
    def _to_signed_float(value: Any) -> Optional[float]:
        """Like _to_float but preserves a leading minus sign.

        Used for fields that can be negative (e.g. priceChangeAmount,
        priceChangePercentage), where stripping '-' would flip the meaning.
        """
        if value is None:
            return None
        if isinstance(value, (int, float)):
            return float(value)
        s = str(value).strip()
        neg = s.startswith("-")
        cleaned = "".join(c for c in s if c.isdigit() or c == ".")
        if not cleaned:
            return None
        try:
            f = float(cleaned)
            return -f if neg else f
        except ValueError:
            return None

    @staticmethod
    def _to_int(value: Any) -> Optional[int]:
        f = LandcomFetcher._to_float(value)
        return int(f) if f is not None else None

    @staticmethod
    def _to_bool(value: Any) -> Optional[bool]:
        """Coerce common truthy/falsy representations to bool, else None."""
        if value is None:
            return None
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return bool(value)
        s = str(value).strip().lower()
        if s in {"true", "1", "yes", "y"}:
            return True
        if s in {"false", "0", "no", "n", ""}:
            return False
        return None

    @staticmethod
    def _str_or_none(value: Any) -> Optional[str]:
        """Return a trimmed string, or None for missing/empty values."""
        if value is None:
            return None
        s = str(value).strip()
        return s or None

    def _map_full_fields(self, raw: Dict[str, Any]) -> Dict[str, Any]:
        """Map the full camelCase Land.com JSON to snake_case model kwargs.

        Returns only the *extended* fields (everything beyond the lite core);
        callers merge this on top of the lite mapping. Every value is optional
        and defaults to None/empty, so a sparse payload never raises.

        Nested objects are mapped into their sub-model kwargs; the caller wraps
        them in the corresponding Pydantic sub-model.
        """
        f, i, b, s = (
            self._to_float,
            self._to_int,
            self._to_bool,
            self._str_or_none,
        )

        # Nested: phones
        phones_raw = raw.get("phones") or {}
        phones = {
            "office": s(phones_raw.get("office")),
            "cell": s(phones_raw.get("cell")),
            "fax": s(phones_raw.get("fax")),
            "toll_free": s(phones_raw.get("tollFree")),
            "preferred": s(phones_raw.get("preferred")),
            "listing": s(phones_raw.get("listing")),
        }

        # Nested: media
        media_raw = raw.get("media") or {}
        media = {
            "youtube": s(media_raw.get("youtube")),
            "matterport": s(media_raw.get("matterport")),
            "vimeo": s(media_raw.get("vimeo")),
            "kuula": s(media_raw.get("kuula")),
            "virtual_tour_link": s(media_raw.get("virtualTourLink")),
        }

        # Nested: socialMedia
        social_raw = raw.get("socialMedia") or {}
        social = {
            "video": s(social_raw.get("video")),
            "linkedin": s(social_raw.get("linkedin")),
            "facebook": s(social_raw.get("facebook")),
            "instagram": s(social_raw.get("instagram")),
        }

        # Nested: brokerMedia
        bmedia_raw = raw.get("brokerMedia") or {}
        broker_media = {
            "youtube": s(bmedia_raw.get("youtube")),
            "matterport": s(bmedia_raw.get("matterport")),
            "vimeo": s(bmedia_raw.get("vimeo")),
            "kuula": s(bmedia_raw.get("kuula")),
        }

        # Nested lists: attachments, priceHistory, landStarAwards
        attachments = [
            {
                "caption": s(a.get("caption")),
                "url": s(a.get("url")),
                "filename": s(a.get("filename")),
            }
            for a in (raw.get("attachments") or [])
            if isinstance(a, dict)
        ]
        price_history = [
            {
                "date": s(h.get("date")),
                "price": f(h.get("price")),
                "price_delta": self._to_signed_float(h.get("priceDelta")),
            }
            for h in (raw.get("priceHistory") or [])
            if isinstance(h, dict)
        ]
        awards = [
            {"quarter": i(a.get("quarter")), "year": i(a.get("year"))}
            for a in (raw.get("landStarAwards") or [])
            if isinstance(a, dict)
        ]

        return {
            # lite extras (also useful in lists)
            "title": s(raw.get("title")),
            "price_display": s(raw.get("priceDisplay")),
            "short_price": s(raw.get("shortPrice")),
            "price_change_amount": self._to_signed_float(raw.get("priceChangeAmount")),
            "price_change_percentage": self._to_signed_float(
                raw.get("priceChangePercentage")
            ),
            "acres_display": s(raw.get("acresDisplay")),
            "beds": i(raw.get("beds")),
            "baths": i(raw.get("baths")),
            "half_baths": i(raw.get("halfBaths")),
            "home_sqft": i(raw.get("homeSqft")),
            "property_types": s(raw.get("propertyTypes")),
            "property_type_bitmask": i(raw.get("propertyTypeBitmask")),
            "status": s(raw.get("status")),
            "has_house": b(raw.get("hasHouse")),
            "listing_level": i(raw.get("listingLevel")),
            "county": s(raw.get("county")),
            "state_abbreviation": s(raw.get("stateAbbreviation")),
            "zip": s(raw.get("zip")),
            "lake": s(raw.get("lake")),
            "region_name": s(raw.get("regionName")),
            "image_count": i(raw.get("imageCount")),
            "has_video": b(raw.get("hasVideo")),
            "has_virtual_tour": b(raw.get("hasVirtualTour")),
            # internal IDs
            "laf_property_id": i(raw.get("lafPropertyId")),
            "lw_property_id": i(raw.get("lwPropertyId")),
            "mls_id": s(raw.get("mlsId")),
            "parcel_id": s(raw.get("parcelId")),
            "geocode_accuracy": i(raw.get("geocodeAccuracy")),
            "account_id": i(raw.get("accountId")),
            "seller_id": i(raw.get("sellerId")),
            # dates
            "insert_date": s(raw.get("insertDate")),
            "listing_date": s(raw.get("listingDate")),
            "last_updated": s(raw.get("lastUpdated")),
            # extended broker / contact
            "broker_company": s(raw.get("brokerCompany")),
            "broker_url": s(raw.get("brokerUrl")),
            "broker_website": s(raw.get("brokerWebsite")),
            "broker_email": s(raw.get("brokerEmail")),
            "broker_license": s(raw.get("brokerLicense")),
            "broker_city": s(raw.get("brokerCity")),
            "broker_state": s(raw.get("brokerState")),
            # media / features
            "has_custom_map": b(raw.get("hasCustomMap")),
            "executive_summary": s(raw.get("executiveSummary")),
            "directions": s(raw.get("directions")),
            "external_link": s(raw.get("externalLink")),
            "disclaimer": s(raw.get("disclaimer")),
            "third_party_map_url": s(raw.get("thirdPartyMapUrl")),
            # flags
            "is_diamond": b(raw.get("isDiamond")),
            "is_platinum": b(raw.get("isPlatinum")),
            "is_gold": b(raw.get("isGold")),
            "is_showcase": b(raw.get("isShowcase")),
            "is_irrigated": b(raw.get("isIrrigated")),
            "is_list_hub_listing": b(raw.get("isListHubListing")),
            # auction
            "auction_id": s(raw.get("auctionId")),
            "auction_title": s(raw.get("auctionTitle")),
            "auction_start_date": s(raw.get("auctionStartDate")),
            "auction_end_date": s(raw.get("auctionEndDate")),
            "auction_bidding_url": s(raw.get("auctionBiddingUrl")),
            "auction_info_url": s(raw.get("auctionInfoUrl")),
            "auction_address": s(raw.get("auctionAddress")),
            "auction_city": s(raw.get("auctionCity")),
            "auction_state": s(raw.get("auctionState")),
            "auction_timezone": s(raw.get("auctionTimezone")),
            "auction_is_online_only": b(raw.get("auctionIsOnlineOnly")),
            # nested
            "highlights": list(raw.get("highlights") or []),
            "_phones": phones,
            "_media": media,
            "_social_media": social,
            "_broker_media": broker_media,
            "_attachments": attachments,
            "_price_history": price_history,
            "_land_star_awards": awards,
            "uploaded_seller_files": raw.get("uploadedSellerFiles"),
        }

    def normalize_full_property(
        self, raw: Dict[str, Any], source: str
    ) -> PropertyFull:
        """Convert a raw payload into the complete PropertyFull schema.

        Builds the lite core first (reusing normalize_raw_property's logic via
        a shared core), then layers every extended field on top. Missing data
        becomes None; only a missing id or unusable acreage raises.
        """
        core = self._build_core_fields(raw)  # may raise PropertyValidationError
        extra = self._map_full_fields(raw)

        # Pop nested dicts and wrap them in their sub-models.
        phones = extra.pop("_phones")
        media = extra.pop("_media")
        social = extra.pop("_social_media")
        broker_media = extra.pop("_broker_media")
        attachments = extra.pop("_attachments")
        price_history = extra.pop("_price_history")
        awards = extra.pop("_land_star_awards")

        data = {
            **core,
            **extra,
            "phones": Phones(**phones),
            "media": MediaLinks(**media),
            "social_media": SocialMedia(**social),
            "broker_media": BrokerMedia(**broker_media),
            "attachments": [Attachment(**a) for a in attachments],
            "price_history": [PriceHistoryEntry(**h) for h in price_history],
            "land_star_awards": [LandStarAward(**a) for a in awards],
        }
        try:
            return PropertyFull(**data)
        except PydanticValidationError as exc:
            raise PropertyValidationError(
                f"Full normalization failed ({source}): {exc}"
            ) from exc