"""CoStar.com market-statistics scraper service.

Unlike the Crexi and LoopNet scrapers (which return individual *listings*), this
service scrapes **market reports** — vacancy, net absorption, rent growth, sale
comps and available inventory for an ``area`` + ``property_type`` — into a
:class:`models.commercial.MarketStats` model.

It shares the rate limiter, retry-with-backoff and value-coercion helpers from
:mod:`services.base_scraper` (via :class:`BaseScraper`), and adds the two things
that make CoStar different:

* **Login.** Credentials come from ``COSTAR_USERNAME`` / ``COSTAR_PASSWORD``.
  When present, :meth:`_ensure_login` posts them once and the cookie rides on a
  persistent ``aiohttp.ClientSession`` for every later request. With no
  credentials the scraper tries the public pages (which may be limited).
* **Stricter rate limit.** Default is 3 requests/minute (vs. 5 for the listing
  sites). CoStar's reports are heavily client-rendered; the selectors here are
  best-effort, and :meth:`fetch_rendered_html` is the seam for a headless
  browser. Percent strings ("8.0%") are parsed into fractions (0.08).
"""

from __future__ import annotations

import asyncio
import os
import random
import re
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import quote

import aiohttp
import structlog
from bs4 import BeautifulSoup
from pydantic import ValidationError as PydanticValidationError

from models.commercial import MarketStats
from services.base_scraper import (
    BaseScraper,
    ScraperError,
    ScrapingError,
    RateLimitError,
    AuthenticationError,
    ValidationError,
    MIN_JITTER,
    MAX_JITTER,
    RateLimiter as _RateLimiter,  # re-exported for backwards-compatible imports
)

logger = structlog.get_logger(__name__)

COSTAR_BASE = "https://www.costar.com"
COSTAR_LOGIN_URL = f"{COSTAR_BASE}/login"
DEFAULT_MAX_REQUESTS_PER_MIN = 3  # CoStar is stricter than the listing sites
DEFAULT_CONCURRENCY = 1


class CostarError(ScraperError):
    """Base error for the CoStar scraper."""


__all__ = [
    "CostarScraper",
    "CostarError",
    "ScrapingError",
    "RateLimitError",
    "AuthenticationError",
    "ValidationError",
]


class CostarScraper(BaseScraper):
    """Scrapes CoStar.com market reports into :class:`MarketStats`."""

    base_url = COSTAR_BASE
    log_prefix = "costar"
    source_name = "costar"

    def __init__(
        self,
        username: Optional[str] = None,
        password: Optional[str] = None,
        proxy_url: Optional[str] = None,
        max_requests_per_min: int = DEFAULT_MAX_REQUESTS_PER_MIN,
        concurrency: int = DEFAULT_CONCURRENCY,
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
        self.username = username or os.getenv("COSTAR_USERNAME") or None
        self.password = password or os.getenv("COSTAR_PASSWORD") or None
        self._session: Optional[aiohttp.ClientSession] = None
        self._logged_in = False
        logger.info(
            "costar_auth_configured",
            authenticated=bool(self.username and self.password),
        )

    @property
    def has_credentials(self) -> bool:
        """True when both username and password are available."""
        return bool(self.username and self.password)

    # ------------------------------------------------------------- session
    async def _get_session(self) -> aiohttp.ClientSession:
        """Return the persistent session, creating it (and a cookie jar) lazily.

        A single session is reused so the login cookie persists across requests.
        """
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=30),
                headers={"User-Agent": self.user_agent},
                cookie_jar=aiohttp.CookieJar(),
            )
        return self._session

    async def close(self) -> None:
        """Close the underlying session. Safe to call multiple times."""
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None
        self._logged_in = False

    async def __aenter__(self) -> "CostarScraper":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.close()

    # --------------------------------------------------------------- login
    async def _ensure_login(self) -> None:
        """Authenticate once if credentials exist; no-op otherwise.

        Posts the credentials to the CoStar login endpoint and relies on the
        session cookie jar to carry the resulting session forward. Idempotent:
        only the first call hits the network.

        Raises:
            AuthenticationError: if a login attempt is made and rejected.
        """
        if self._logged_in or not self.has_credentials:
            return
        session = await self._get_session()
        await self._rate.acquire()
        payload = {"username": self.username, "password": self.password}
        try:
            async with session.post(
                COSTAR_LOGIN_URL, data=payload, proxy=self.proxy_url
            ) as resp:
                if resp.status in (401, 403):
                    raise AuthenticationError(
                        f"CoStar login rejected (HTTP {resp.status})"
                    )
                if resp.status >= 400:
                    raise AuthenticationError(
                        f"CoStar login failed (HTTP {resp.status})"
                    )
        except aiohttp.ClientError as exc:
            raise AuthenticationError(f"CoStar login request failed: {exc}") from exc
        self._logged_in = True
        logger.info("costar_login_ok", user=self.username)

    # ----------------------------------------------------------------- HTTP
    async def _http_get(self, url: str) -> str:
        """GET ``url`` on the persistent session, after ensuring login.

        Honors the rate limit, semaphore and jitter.

        Raises:
            RateLimitError: on HTTP 429.
            AuthenticationError: on HTTP 401/403 (login required/expired).
            ScrapingError: on any other non-200 status or transport error.
        """
        await self._ensure_login()
        session = await self._get_session()
        await self._rate.acquire()
        async with self._sem:
            if self._jitter:
                await asyncio.sleep(random.uniform(MIN_JITTER, MAX_JITTER))
            start = time.monotonic()
            try:
                async with session.get(
                    url,
                    proxy=self.proxy_url,
                    headers={"Accept": "text/html,application/xhtml+xml"},
                ) as resp:
                    if resp.status == 429:
                        logger.warning("costar_rate_limited", url=url)
                        raise RateLimitError(f"HTTP 429 for {url}")
                    if resp.status in (401, 403):
                        raise AuthenticationError(
                            f"HTTP {resp.status} for {url} (login required)"
                        )
                    if resp.status != 200:
                        raise ScrapingError(f"HTTP {resp.status} for {url}")
                    html = await resp.text()
            except aiohttp.ClientError as exc:
                raise ScrapingError(f"HTTP request failed for {url}: {exc}") from exc
            logger.info(
                "costar_http_get",
                url=url,
                bytes=len(html),
                elapsed=round(time.monotonic() - start, 3),
            )
            return html

    # ------------------------------------------------------------ URL build
    @staticmethod
    def _slugify(value: str) -> str:
        """Lowercase, hyphenate, strip punctuation for a URL path segment."""
        slug = re.sub(r"[^a-z0-9]+", "-", value.strip().lower()).strip("-")
        return slug or quote(value.strip())

    @classmethod
    def _build_market_url(cls, area: str, property_type: str) -> str:
        """Build a CoStar market-report URL: ``/market/{area}/{property_type}``."""
        return (
            f"{COSTAR_BASE}/market/"
            f"{cls._slugify(area)}/{cls._slugify(property_type)}"
        )

    # ----------------------------------------------------------- public API
    async def get_market_stats(self, area: str, property_type: str) -> MarketStats:
        """Fetch and parse the full market report for ``area`` + ``property_type``.

        Args:
            area: Metro / submarket name (e.g. "Dallas-Fort Worth").
            property_type: "industrial", "office", "retail", "land", ...

        Returns:
            A :class:`MarketStats` with every metric the report exposes; missing
            metrics are left as None.

        Raises:
            ValidationError: if the parsed data fails model validation.
        """
        url = self._build_market_url(area, property_type)
        html = await self._with_retry(
            lambda: self._http_get(url), what="costar_market_stats"
        )
        return self._normalize_market_html(html, area, property_type)

    async def get_vacancy_rate(self, area: str, property_type: str) -> Optional[float]:
        """Return the vacancy rate as a fraction (0.08 == 8%), or None."""
        stats = await self.get_market_stats(area, property_type)
        return stats.vacancy_rate

    async def get_absorption_rate(
        self, area: str, property_type: str
    ) -> Optional[float]:
        """Return net SF absorbed per month (may be negative), or None."""
        stats = await self.get_market_stats(area, property_type)
        return stats.absorption_rate

    async def get_rent_growth_rates(
        self, area: str, property_type: str
    ) -> Dict[str, Optional[float]]:
        """Return rent growth as ``{"1yr":, "3yr":, "5yr":}`` fractions."""
        stats = await self.get_market_stats(area, property_type)
        return {
            "1yr": stats.rent_growth_1yr,
            "3yr": stats.rent_growth_3yr,
            "5yr": stats.rent_growth_5yr,
        }

    async def get_sales_rates(
        self, area: str, property_type: str
    ) -> Dict[str, Optional[float]]:
        """Return sale comps: ``{avg_price_per_sf, avg_cap_rate, volume_1yr}``."""
        stats = await self.get_market_stats(area, property_type)
        return {
            "avg_price_per_sf": stats.sale_price_per_sf,
            "avg_cap_rate": stats.sale_cap_rate,
            "volume_1yr": stats.sale_volume_1yr,
        }

    async def get_asking_rents(
        self, area: str, property_type: str
    ) -> Dict[str, Optional[float]]:
        """Return asking rents: ``{avg, median, min, max}``."""
        stats = await self.get_market_stats(area, property_type)
        return {
            "avg": stats.asking_rent_avg,
            "median": stats.asking_rent_median,
            "min": stats.asking_rent_min,
            "max": stats.asking_rent_max,
        }

    async def get_available_space(
        self, area: str, property_type: str
    ) -> Optional[float]:
        """Return total SF available on the market, or None."""
        stats = await self.get_market_stats(area, property_type)
        return stats.available_space

    # --------------------------------------------------------- HTML parsing
    def _normalize_market_html(
        self, raw_html: str, area: str, property_type: str
    ) -> MarketStats:
        """Convert a CoStar market-report page into a :class:`MarketStats`.

        Looks for values in two places: labeled stat tiles / figures
        (``[data-stat]``, ``.stat-tile``) and label/value table rows. Percent
        strings are converted to fractions; "$1.2M"/"50K SF" style values are
        expanded. Missing metrics stay None.
        """
        soup = BeautifulSoup(raw_html, "html.parser")
        table = self._extract_label_value_map(soup)

        def pick(*labels: str) -> Optional[str]:
            for lbl in labels:
                if lbl in table:
                    return table[lbl]
            return None

        data = {
            "area": area,
            "property_type": property_type,
            "vacancy_rate": self._pct_to_fraction(
                pick("vacancy", "vacancy rate")
            ),
            "absorption_rate": self._expand_number(
                pick("absorption", "net absorption", "absorption rate")
            ),
            "rent_growth_1yr": self._pct_to_fraction(
                pick("rent growth 1yr", "1yr rent growth", "rent growth 1 yr")
            ),
            "rent_growth_3yr": self._pct_to_fraction(
                pick("rent growth 3yr", "3yr rent growth", "rent growth 3 yr")
            ),
            "rent_growth_5yr": self._pct_to_fraction(
                pick("rent growth 5yr", "5yr rent growth", "rent growth 5 yr")
            ),
            "asking_rent_avg": self._expand_number(
                pick("asking rent avg", "average asking rent", "avg asking rent")
            ),
            "asking_rent_median": self._expand_number(
                pick("asking rent median", "median asking rent")
            ),
            "asking_rent_min": self._expand_number(
                pick("asking rent min", "min asking rent")
            ),
            "asking_rent_max": self._expand_number(
                pick("asking rent max", "max asking rent")
            ),
            "sale_price_per_sf": self._expand_number(
                pick("sale price per sf", "avg price per sf", "price per sf")
            ),
            "sale_cap_rate": self._pct_to_fraction(
                pick("cap rate", "avg cap rate", "average cap rate")
            ),
            "sale_volume_1yr": self._expand_number(
                pick("sales volume", "sale volume", "volume 1yr", "sales volume 1yr")
            ),
            "available_space": self._expand_number(
                pick("available space", "available sf", "total available")
            ),
            "source": "costar",
            "date_fetched": datetime.now(timezone.utc),
        }
        try:
            stats = MarketStats(**data)
        except PydanticValidationError as exc:
            raise ValidationError(f"Market stats normalization failed: {exc}") from exc
        logger.info(
            "costar_market_parsed",
            area=area,
            property_type=property_type,
            vacancy=stats.vacancy_rate,
        )
        return stats

    @staticmethod
    def _extract_label_value_map(soup: BeautifulSoup) -> Dict[str, str]:
        """Build a ``{normalized_label: raw_value}`` map from the report.

        Pulls from two common shapes:
        * stat tiles: an element with ``data-stat`` (label) + ``data-value``,
          or a ``.stat-tile`` containing ``.stat-label`` + ``.stat-value``;
        * tables: ``<tr>`` rows whose first cell is a label and second a value.
        Labels are lowercased and whitespace-collapsed for stable lookup.
        """

        def norm(text: str) -> str:
            return re.sub(r"\s+", " ", text or "").strip().lower()

        out: Dict[str, str] = {}

        # data-stat / data-value tiles
        for el in soup.select("[data-stat]"):
            label = norm(el.get("data-stat", ""))
            value = el.get("data-value") or el.get_text(strip=True)
            if label and value:
                out.setdefault(label, str(value))

        # .stat-tile / .metric-tile composites
        for tile in soup.select(".stat-tile, .metric-tile, .market-stat"):
            label_el = tile.select_one(".stat-label, .metric-label, .label")
            value_el = tile.select_one(".stat-value, .metric-value, .value")
            if label_el and value_el:
                label = norm(label_el.get_text(strip=True))
                value = value_el.get_text(strip=True)
                if label and value:
                    out.setdefault(label, value)

        # label/value table rows
        for row in soup.select("tr"):
            cells = row.find_all(["td", "th"])
            if len(cells) >= 2:
                label = norm(cells[0].get_text(strip=True))
                value = cells[1].get_text(strip=True)
                if label and value:
                    out.setdefault(label, value)

        return out

    # -------------------------------------------------------- value parsing
    @staticmethod
    def _pct_to_fraction(value: Any) -> Optional[float]:
        """Parse a percent string/number into a fraction.

        "8.0%" -> 0.08, "8" -> 0.08, 0.08 -> 0.08. A bare number >= 1 is treated
        as a whole-percent (8 -> 0.08); a value already < 1 with no '%' is
        assumed to be a fraction already. Negative signs are preserved.
        """
        if value is None:
            return None
        if isinstance(value, (int, float)):
            f = float(value)
            return f / 100.0 if abs(f) >= 1 else f
        s = str(value).strip()
        has_pct = "%" in s
        neg = s.lstrip().startswith("-")
        cleaned = "".join(c for c in s if c.isdigit() or c == ".")
        if cleaned.count(".") > 1:
            cleaned = cleaned.replace(".", "", cleaned.count(".") - 1)
        if not cleaned:
            return None
        try:
            num = float(cleaned)
        except ValueError:
            return None
        if neg:
            num = -num
        if has_pct:
            return num / 100.0
        # No explicit '%': a magnitude >= 1 is a whole percent, else a fraction.
        return num / 100.0 if abs(num) >= 1 else num

    @staticmethod
    def _expand_number(value: Any) -> Optional[float]:
        """Parse a human number with K/M/B suffixes and currency/commas.

        "$1.2M" -> 1_200_000, "50K SF" -> 50_000, "1,250,000" -> 1_250_000,
        "-30K" -> -30_000. Returns None if nothing numeric is present.
        """
        if value is None:
            return None
        if isinstance(value, (int, float)):
            return float(value)
        s = str(value).strip().lower()
        neg = s.lstrip().startswith("-") or s.lstrip().startswith("(")
        mult = 1.0
        if "b" in s:
            mult = 1_000_000_000.0
        elif "m" in s:
            mult = 1_000_000.0
        elif "k" in s:
            mult = 1_000.0
        cleaned = "".join(c for c in s if c.isdigit() or c == ".")
        if cleaned.count(".") > 1:
            cleaned = cleaned.replace(".", "", cleaned.count(".") - 1)
        if not cleaned:
            return None
        try:
            num = float(cleaned) * mult
        except ValueError:
            return None
        return -num if neg else num