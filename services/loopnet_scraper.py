"""LoopNet.com commercial-real-estate scraper service.

Scrapes LoopNet.com directly with ``aiohttp`` + ``BeautifulSoup`` — no API key
is required (a free LoopNet.com signup lets a human view listings; the scraper
reads the public search/listing pages).

The HTTP/retry/coercion/normalization machinery lives in
:mod:`services.base_scraper`. This module supplies only the LoopNet-specific
pieces: the path-based ``/search/{type}-properties/{location}/`` URL builder, the
``search_commercial`` method (plus industrial/office wrappers),
``get_property_details``, and the CSS-selector maps the base normalizer reads.

LoopNet leans on client-side rendering; the selectors are best-effort against the
server-rendered markup and embedded JSON-LD. Override :meth:`fetch_rendered_html`
with a headless browser for AJAX-only pages.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional
from urllib.parse import quote, urlencode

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

LOOPNET_BASE = "https://www.loopnet.com"
DEFAULT_MAX_REQUESTS_PER_MIN = 5

# LoopNet path slugs for the supported property types.
PROPERTY_TYPE_SLUGS = {
    "industrial": "industrial",
    "office": "office",
    "retail": "retail",
    "land": "land",
}


class LoopNetError(ScraperError):
    """Base error for the LoopNet scraper."""


__all__ = [
    "LoopNetScraper",
    "LoopNetError",
    "ScrapingError",
    "RateLimitError",
    "ValidationError",
]


class LoopNetScraper(BaseListingScraper):
    """Scrapes LoopNet.com commercial listings into commercial models."""

    base_url = LOOPNET_BASE
    log_prefix = "loopnet"
    source_name = "loopnet"
    id_url_segment = "Listing"
    image_host = "loopnet"

    html_field_selectors: Dict[str, Any] = {
        "price": (".listing-price, [data-listing-price]", "data-listing-price"),
        "square_feet": (".sqft, .property-size, [data-size]", "data-size"),
        "address": ".street-address, .property-address",
        "city": (".city, [data-city]", "data-city"),
        "state": (".state, [data-state]", "data-state"),
        "zip_code": (".zip, .postal-code, [data-zip]", "data-zip"),
        "cap_rate": (".cap-rate-info, [data-cap-rate]", "data-cap-rate"),
        "noi": (".noi-info, [data-noi]", "data-noi"),
        "broker_name": ".broker-name, .agent-name, .broker",
        "broker_phone": (".broker-phone, .agent-phone, [data-phone]", "data-phone"),
        "year_built": (".year-built, [data-year-built]", "data-year-built"),
    }
    card_selectors = (
        "article.placard",
        "[data-id='placard']",
        ".placard-pseudo",
        "li.placard",
        ".search-result-item",
        "a[href*='/Listing/']",
    )
    detail_selectors: Dict[str, List[str]] = {
        "description": [
            ".description-text",
            "[data-testid='description']",
            ".property-description",
        ],
        "annual_taxes": [".annual-taxes", ".taxes-info", "[data-field='annualTaxes']"],
        "tax_assessment": [".tax-assessment", "[data-field='taxAssessment']"],
        "utility_costs": [".utility-costs"],
        "insurance_costs": [".insurance-costs"],
        "maintenance_costs": [".maintenance-costs", ".cam-info"],
        "recent_renovations": [".renovations", ".recent-renovations"],
        "environmental_issues": [".environmental", ".environmental-info"],
        "easements": [".easements"],
        "flood_zone": [".flood-zone", "[data-field='floodZone']"],
        "zoning": [".zoning-info", ".zoning", "[data-field='zoning']"],
        "parking_spaces": [".parking-info", ".parking-spaces", ".parking"],
        "loading_docks": [".loading-docks", "[data-field='loadingDocks']"],
        "ceiling_height": [".ceiling-height", ".clear-height"],
        "power_capacity": [".power-info", ".power-capacity", ".power"],
        "rail_access": [".rail-access", "[data-amenity='rail']"],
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
    def _slugify_location(area: str) -> str:
        """Turn a free-text location into a LoopNet path slug.

        "Dallas, TX" -> "dallas-tx". Falls back to URL-encoding if the slug
        would be empty.
        """
        slug = (
            area.strip()
            .lower()
            .replace(",", "")
            .replace(".", "")
            .replace("  ", " ")
            .replace(" ", "-")
        )
        slug = "-".join(p for p in slug.split("-") if p)
        return slug or quote(area.strip())

    @classmethod
    def _build_search_url(
        cls,
        property_type: str,
        area: str,
        *,
        min_sf: Optional[float] = None,
        max_sf: Optional[float] = None,
        max_price: Optional[float] = None,
        page: int = 1,
    ) -> str:
        """Build a LoopNet search URL.

        Shape: ``/search/{type}-properties/{location}/{page}/?<params>``.
        Unknown property types fall back to the raw value as the slug.
        """
        slug = PROPERTY_TYPE_SLUGS.get(property_type, property_type)
        location = cls._slugify_location(area)
        path = f"{LOOPNET_BASE}/search/{slug}-properties/{location}/"
        if page > 1:
            path += f"{page}/"
        params: Dict[str, Any] = {}
        if min_sf is not None:
            params["min-square-feet"] = int(min_sf)
        if max_sf is not None:
            params["max-square-feet"] = int(max_sf)
        if max_price is not None:
            params["max-price"] = int(max_price)
        if params:
            path += f"?{urlencode(params)}"
        return path

    async def search_commercial(
        self,
        area: str,
        property_type: str,
        min_sf: float,
        max_sf: float,
        max_price: float,
        max_pages: int = 10,
    ) -> List[CommercialProperty]:
        """Search LoopNet for commercial properties of a given type.

        Args:
            area: Location string (city, "City, ST", county, or ZIP).
            property_type: One of "industrial", "office", "retail", "land".
            min_sf: Minimum building square footage (acreage filter for land).
            max_sf: Maximum building square footage.
            max_price: Maximum asking price (USD).
            max_pages: Safety cap on pagination.

        Returns:
            Normalized :class:`CommercialProperty` list. Listings that fail to
            normalize are logged and skipped.
        """
        all_props: List[CommercialProperty] = []
        for page in range(1, max_pages + 1):
            url = self._build_search_url(
                property_type,
                area,
                min_sf=min_sf,
                max_sf=max_sf,
                max_price=max_price,
                page=page,
            )
            html = await self._with_retry(
                lambda u=url: self._http_get(u),
                what=f"loopnet_search_{property_type}_p{page}",
            )
            cards = self._extract_listing_cards(html)
            if not cards:
                logger.info("loopnet_search_page_empty", type=property_type, page=page)
                break
            for card_html in cards:
                try:
                    all_props.append(
                        self.normalize_raw_listing(
                            card_html, property_type=property_type
                        )
                    )
                except ValidationError as exc:
                    logger.warning("loopnet_normalize_skip", error=str(exc))
                    continue
        logger.info("loopnet_search_done", type=property_type, count=len(all_props))
        return all_props

    async def search_industrial(
        self, area: str, min_sf: float, max_sf: float, max_price: float
    ) -> List[CommercialProperty]:
        """Wrapper for :meth:`search_commercial` with ``property_type='industrial'``."""
        return await self.search_commercial(
            area, "industrial", min_sf, max_sf, max_price
        )

    async def search_office(
        self, area: str, min_sf: float, max_sf: float, max_price: float
    ) -> List[CommercialProperty]:
        """Wrapper for :meth:`search_commercial` with ``property_type='office'``."""
        return await self.search_commercial(area, "office", min_sf, max_sf, max_price)

    async def get_property_details(
        self, property_url: str
    ) -> CommercialPropertyDetail:
        """Fetch a full LoopNet property page and parse the detailed fields.

        Args:
            property_url: Absolute LoopNet listing URL.

        Returns:
            A :class:`CommercialPropertyDetail` with as many extended fields
            populated as the page exposes (rest default to None).
        """
        html = await self._with_retry(
            lambda: self._http_get(property_url), what="loopnet_details"
        )
        base = self.normalize_raw_listing(html, listing_url=property_url)
        return self.normalize_raw_details(html, base)

    # ----------------------------------------------------- compat shims
    @classmethod
    def _extract_listing_cards(cls, html: str) -> List[str]:  # type: ignore[override]
        """Static-style card extraction using LoopNet's card selectors."""
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(html, "html.parser")
        for sel in cls.card_selectors:
            cards = soup.select(sel)
            if cards:
                return [str(c) for c in cards]
        return []

    @classmethod
    def _id_from_url(cls, url: str, segment: Optional[str] = None) -> Optional[str]:  # type: ignore[override]
        """LoopNet id-from-url; defaults the segment to ``Listing``."""
        return super()._id_from_url(url, segment or cls.id_url_segment)