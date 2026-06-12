"""Crexi.com commercial-real-estate scraper service.

Scrapes Crexi.com directly with ``aiohttp`` + ``BeautifulSoup`` — no API key is
required (a free Crexi.com signup lets a human view listings; the scraper reads
the public listing/search pages).

The HTTP/retry/coercion/normalization machinery lives in
:mod:`services.base_scraper`. This module supplies only the Crexi-specific
pieces: the ``/properties?...`` search-URL builder, the per-type search methods,
``get_property_details``, and the CSS-selector maps the base normalizer reads.

Crexi serves a lot of its listing data through client-side AJAX. The selectors
are best-effort against the server-rendered markup and embedded JSON-LD /
``__NEXT_DATA__`` blobs. When a page is fully AJAX-rendered, override
:meth:`fetch_rendered_html` with a headless browser.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional
from urllib.parse import urlencode

import structlog

from models.commercial import CommercialProperty, CommercialPropertyDetail
from services.base_scraper import (
    BaseListingScraper,
    ScraperError,
    ScrapingError,
    RateLimitError,
    ValidationError,
    RateLimiter as _RateLimiter,  # re-exported for backwards-compatible imports
)

logger = structlog.get_logger(__name__)

CREXI_BASE = "https://www.crexi.com"
DEFAULT_MAX_REQUESTS_PER_MIN = 5


class CrexiError(ScraperError):
    """Base error for the Crexi scraper."""


__all__ = [
    "CrexiScraper",
    "CrexiError",
    "ScrapingError",
    "RateLimitError",
    "ValidationError",
]


class CrexiScraper(BaseListingScraper):
    """Scrapes Crexi.com commercial listings into commercial models."""

    base_url = CREXI_BASE
    log_prefix = "crexi"
    source_name = "crexi"
    id_url_segment = "properties"
    image_host = "crexi"

    html_field_selectors: Dict[str, Any] = {
        "price": (".property-price, [data-price]", "data-price"),
        "square_feet": (".square-feet, .size, [data-size]", "data-size"),
        "address": ".address, .property-address",
        "city": (".city, [data-city]", "data-city"),
        "state": (".state, [data-state]", "data-state"),
        "cap_rate": (".cap-rate, [data-cap-rate]", "data-cap-rate"),
        "noi": (".noi, [data-noi]", "data-noi"),
        "broker_name": ".broker-name, .broker",
        "broker_phone": (".broker-phone, [data-phone]", "data-phone"),
        "year_built": (".year-built, [data-year-built]", "data-year-built"),
    }
    card_selectors = (
        "[data-testid='property-tile']",
        "crexi-property-tile",
        ".property-tile",
        "[data-cy='propertyCard']",
        "article.property-card",
        "a[href*='/properties/']",
    )
    detail_selectors: Dict[str, List[str]] = {
        "description": [
            "[data-testid='description']",
            ".property-description",
            ".description",
        ],
        "annual_taxes": [".annual-taxes", "[data-field='annualTaxes']"],
        "tax_assessment": [".tax-assessment", "[data-field='taxAssessment']"],
        "utility_costs": [".utility-costs"],
        "insurance_costs": [".insurance-costs"],
        "maintenance_costs": [".maintenance-costs"],
        "recent_renovations": [".renovations", ".recent-renovations"],
        "environmental_issues": [".environmental"],
        "easements": [".easements"],
        "flood_zone": [".flood-zone", "[data-field='floodZone']"],
        "zoning": [".zoning", "[data-field='zoning']"],
        "parking_spaces": [".parking-spaces", ".parking"],
        "loading_docks": [".loading-docks", "[data-field='loadingDocks']"],
        "ceiling_height": [".ceiling-height", ".clear-height"],
        "power_capacity": [".power-capacity", ".power"],
        "rail_access": [".rail-access", "[data-feature='rail']"],
    }

    def __init__(
        self,
        proxy_url: Optional[str] = None,
        max_requests_per_min: int = DEFAULT_MAX_REQUESTS_PER_MIN,
        concurrency: int = 2,
        user_agent: Optional[str] = None,
        jitter: bool = True,
    ) -> None:
        kwargs: Dict[str, Any] = dict(
            proxy_url=proxy_url,
            max_requests_per_min=max_requests_per_min,
            concurrency=concurrency,
            jitter=jitter,
        )
        if user_agent is not None:
            kwargs["user_agent"] = user_agent
        super().__init__(**kwargs)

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

    async def search_industrial(
        self, area: str, min_sf: float, max_sf: float, max_price: float
    ) -> List[CommercialProperty]:
        """Search Crexi for industrial / warehouse properties.

        Args:
            area: Location string (city, "City, ST", county, or ZIP).
            min_sf: Minimum building square footage.
            max_sf: Maximum building square footage.
            max_price: Maximum asking price (USD).

        Returns:
            Normalized :class:`CommercialProperty` list (property_type
            ``"industrial"``); listings that fail to normalize are skipped.
        """
        return await self._search(
            "industrial", area, min_sf=min_sf, max_sf=max_sf, max_price=max_price
        )

    async def search_office(
        self, area: str, min_sf: float, max_sf: float, max_price: float
    ) -> List[CommercialProperty]:
        """Search Crexi for office properties (property_type ``"office"``)."""
        return await self._search(
            "office", area, min_sf=min_sf, max_sf=max_sf, max_price=max_price
        )

    async def search_retail(
        self, area: str, min_sf: float, max_sf: float, max_price: float
    ) -> List[CommercialProperty]:
        """Search Crexi for retail properties (property_type ``"retail"``).

        Args:
            area: Location string (city, "City, ST", county, or ZIP).
            min_sf: Minimum building square footage.
            max_sf: Maximum building square footage.
            max_price: Maximum asking price (USD).

        Returns:
            Normalized :class:`CommercialProperty` list (property_type
            ``"retail"``); listings that fail to normalize are skipped.
        """
        return await self._search(
            "retail", area, min_sf=min_sf, max_sf=max_sf, max_price=max_price
        )

    async def search_land(
        self, area: str, min_acres: float, max_acres: float, max_price: float
    ) -> List[CommercialProperty]:
        """Search Crexi for land parcels (property_type ``"land"``).

        Land is measured in acres rather than square feet; ``acres`` and
        ``price_per_acre`` are populated on the returned models.
        """
        return await self._search(
            "land", area, min_acres=min_acres, max_acres=max_acres, max_price=max_price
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
                lambda u=url: self._http_get(u),
                what=f"crexi_search_{property_type}_p{page}",
            )
            cards = self._extract_listing_cards(html)
            if not cards:
                logger.info("crexi_search_page_empty", type=property_type, page=page)
                break
            for card_html in cards:
                try:
                    all_props.append(
                        self.normalize_raw_listing(
                            card_html, property_type=property_type
                        )
                    )
                except ValidationError as exc:
                    logger.warning("crexi_normalize_skip", error=str(exc))
                    continue
        logger.info("crexi_search_done", type=property_type, count=len(all_props))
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

    # ----------------------------------------------------- compat shims
    # These preserve the original call signatures (static, segment-free) used
    # by callers and tests, delegating to the parameterized base helpers.
    @classmethod
    def _extract_listing_cards(cls, html: str) -> List[str]:  # type: ignore[override]
        """Static-style card extraction using Crexi's card selectors."""
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(html, "html.parser")
        for sel in cls.card_selectors:
            cards = soup.select(sel)
            if cards:
                return [str(c) for c in cards]
        return []

    @classmethod
    def _id_from_url(cls, url: str, segment: Optional[str] = None) -> Optional[str]:  # type: ignore[override]
        """Crexi id-from-url; defaults the segment to ``properties``."""
        return super()._id_from_url(url, segment or cls.id_url_segment)