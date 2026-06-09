"""Property analysis service: area statistics, underprice scoring, outskirts.

The analyzer reads properties from the database (via PropertyRepository),
computes per-area price statistics, scores listings for how far below the
area average they sit, and flags "outskirts" parcels near a city.

Drive-time computation is delegated to an optional location service. When
none is supplied, the analyzer falls back to a straight-line (haversine)
radius check, as permitted by the spec.
"""

from __future__ import annotations

import json
import math
import statistics
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Protocol

import structlog

from database.db import DatabaseSession, get_database
from database.models import PropertyModel
from database.repositories import PropertyRepository
from models.property import AreaStats, Property, UnderpricedProperty

logger = structlog.get_logger(__name__)

# Scoring constants (from spec).
_DISCOUNT_FLOOR = -0.50  # 50% below avg -> score 100
_DISCOUNT_CEIL = 0.10    # 10% above avg -> score 0
_SCORE_SPAN = _DISCOUNT_CEIL - _DISCOUNT_FLOOR  # 0.60

# Outskirts radius fallback (miles) when no drive-time service is available.
_DEFAULT_RADIUS_MILES = 25.0
# Rough miles/minute for converting drive-time budget to a radius fallback.
_MILES_PER_DRIVE_MIN = 0.6  # ~36 mph average on rural roads

_STATS_CACHE_TTL_SECONDS = 3600.0  # 1 hour


# --------------------------------------------------------------------------
# Optional location-service contract
# --------------------------------------------------------------------------
class LocationServiceProtocol(Protocol):
    """Minimal interface the analyzer needs from a location service."""

    async def geocode_city(self, city: str) -> Optional[tuple[float, float]]:
        ...

    async def drive_time_minutes(
        self, origin: tuple[float, float], dest: tuple[float, float]
    ) -> Optional[float]:
        ...


# --------------------------------------------------------------------------
# Module-level helper functions
# --------------------------------------------------------------------------
def calculate_median(values: List[float]) -> float:
    """Median of a list; 0.0 for empty input."""
    if not values:
        return 0.0
    return float(statistics.median(values))


def calculate_std_dev(values: List[float]) -> float:
    """Population standard deviation; 0.0 for <2 values."""
    if len(values) < 2:
        return 0.0
    return float(statistics.pstdev(values))


def normalize_score(value: float, min_val: float, max_val: float) -> float:
    """Scale ``value`` from [min_val, max_val] to [0, 100], clamped."""
    if max_val == min_val:
        return 0.0
    pct = (value - min_val) / (max_val - min_val) * 100.0
    return max(0.0, min(100.0, pct))


def haversine_miles(
    a: tuple[float, float], b: tuple[float, float]
) -> float:
    """Great-circle distance in miles between two (lat, lon) points."""
    lat1, lon1 = a
    lat2, lon2 = b
    r = 3958.8  # Earth radius, miles
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    h = (
        math.sin(dphi / 2) ** 2
        + math.cos(p1) * math.cos(p2) * math.sin(dlambda / 2) ** 2
    )
    return 2 * r * math.asin(math.sqrt(h))


# --------------------------------------------------------------------------
# Analyzer
# --------------------------------------------------------------------------
class PropertyAnalyzer:
    """Computes area stats, underprice scores, and outskirts flags."""

    def __init__(
        self,
        db: Optional[DatabaseSession] = None,
        location_service: Optional[LocationServiceProtocol] = None,
    ) -> None:
        self._db = db or get_database()
        self._location = location_service
        # area-stats cache: key -> (expires_at, AreaStats)
        self._stats_cache: Dict[str, tuple[float, AreaStats]] = {}

    # -- model conversion -------------------------------------------------
    @staticmethod
    def _to_property(row: PropertyModel) -> Property:
        """Convert an ORM row into a Pydantic Property."""
        def _loads(text: Optional[str], default):
            if not text:
                return default
            try:
                return json.loads(text)
            except (json.JSONDecodeError, TypeError):
                return default

        return Property(
            property_id=row.property_id,
            price=row.price,
            acres=row.acres,
            price_per_acre=row.price_per_acre,
            lat=row.lat,
            lon=row.lon,
            address=row.address or "",
            city=row.city or "",
            state=row.state or "",
            zip_code=row.zip_code or "",
            listing_url=row.listing_url or "",
            broker_name=row.broker_name or "",
            broker_phone=row.broker_phone or "",
            amenities=_loads(row.amenities, []),
            images=_loads(row.images, []),
            boundary_polygon=_loads(row.boundary_polygon, None),
            utilities=row.utilities,
            zoning=row.zoning,
            year_built=row.year_built,
            lot_shape=row.lot_shape,
            property_type=row.property_type or "residential_land",
            found_date=row.found_date,
            area_name=row.area_name,
        )

    # -- area stats -------------------------------------------------------
    async def compute_area_stats(
        self, area: str, property_type: str = "residential_land"
    ) -> AreaStats:
        """Compute price-per-acre statistics for an area + property type.

        Results are cached for one hour keyed on (area, property_type).
        Empty areas return an all-zero AreaStats.
        """
        cache_key = f"{area.lower()}::{property_type}"
        cached = self._stats_cache.get(cache_key)
        if cached and cached[0] > time.monotonic():
            logger.debug("area_stats_cache_hit", area=area, type=property_type)
            return cached[1]

        async with self._db.session() as session:
            repo = PropertyRepository(session)
            rows = await repo.get_by_area(area)

        filtered = [r for r in rows if r.property_type == property_type]
        ppas = [r.price_per_acre for r in filtered if r.price_per_acre > 0]

        if not ppas:
            logger.info("area_stats_empty", area=area, type=property_type)
            stats = AreaStats(
                area_name=area,
                avg_price_per_acre=0.0,
                median_price_per_acre=0.0,
                min_price_per_acre=0.0,
                max_price_per_acre=0.0,
                total_listings=len(filtered),
                std_dev_price_per_acre=0.0,
                date_computed=datetime.now(timezone.utc),
                sample_size=0,
            )
        else:
            stats = AreaStats(
                area_name=area,
                avg_price_per_acre=float(statistics.fmean(ppas)),
                median_price_per_acre=calculate_median(ppas),
                min_price_per_acre=float(min(ppas)),
                max_price_per_acre=float(max(ppas)),
                total_listings=len(filtered),
                std_dev_price_per_acre=calculate_std_dev(ppas),
                date_computed=datetime.now(timezone.utc),
                sample_size=len(ppas),
            )
            logger.info(
                "area_stats_computed",
                area=area,
                type=property_type,
                avg=round(stats.avg_price_per_acre, 2),
                median=round(stats.median_price_per_acre, 2),
                sample=stats.sample_size,
            )

        self._stats_cache[cache_key] = (
            time.monotonic() + _STATS_CACHE_TTL_SECONDS,
            stats,
        )
        return stats

    # -- scoring ----------------------------------------------------------
    def score_underpricing(
        self, property_obj: Property, area_stats: AreaStats
    ) -> UnderpricedProperty:
        """Score a single property's underpricing relative to area average.

        discount = (ppa - avg) / avg   (negative = below average = good)
        score    = clamp((discount + 0.50) / 0.60 * 100, 0, 100)
        """
        avg = area_stats.avg_price_per_acre
        if avg > 0:
            discount = (property_obj.price_per_acre - avg) / avg
        else:
            discount = 0.0  # no baseline -> neutral

        # More-negative discount (further below average) => higher score.
        # discount == _DISCOUNT_FLOOR (-0.50) -> 100; == _DISCOUNT_CEIL (0.10) -> 0.
        score = max(
            0.0,
            min(100.0, (_DISCOUNT_CEIL - discount) / _SCORE_SPAN * 100.0),
        )

        logger.debug(
            "scored",
            property_id=property_obj.property_id,
            ppa=property_obj.price_per_acre,
            avg=round(avg, 2),
            discount=round(discount, 4),
            score=round(score, 1),
        )

        return UnderpricedProperty(
            **property_obj.model_dump(),
            underprice_score=round(score, 2),
            discount_percentage=round(discount, 4),
            area_avg_price_per_acre=avg,
            is_outskirts=False,
            drive_time_to_city_min=None,
        )

    # -- find underpriced -------------------------------------------------
    async def find_underpriced(
        self,
        area: str,
        min_acres: float,
        max_acres: float,
        discount_threshold: float = 0.20,
        property_type: str = "residential_land",
    ) -> List[UnderpricedProperty]:
        """Find properties at least ``discount_threshold`` below area average.

        Scoring is done against the area average for ``property_type``, and
        only properties of that same type are considered, so a farm is never
        scored against residential comps. Returns UnderpricedProperty list
        sorted by score descending.
        """
        async with self._db.session() as session:
            repo = PropertyRepository(session)
            rows = await repo.get_by_area(area)

        in_range = [
            r
            for r in rows
            if min_acres <= r.acres <= max_acres
            and r.property_type == property_type
        ]
        stats = await self.compute_area_stats(area, property_type)

        scored = [
            self.score_underpricing(self._to_property(r), stats) for r in in_range
        ]
        # discount <= -threshold  (e.g. <= -0.20)
        matched = [
            p for p in scored if p.discount_percentage <= -abs(discount_threshold)
        ]
        matched.sort(key=lambda p: p.underprice_score, reverse=True)
        logger.info(
            "find_underpriced",
            area=area,
            in_range=len(in_range),
            matched=len(matched),
            threshold=discount_threshold,
        )
        return matched

    # -- outskirts --------------------------------------------------------
    async def _city_center(self, city: str) -> Optional[tuple[float, float]]:
        if self._location is not None:
            try:
                return await self._location.geocode_city(city)
            except Exception as exc:
                logger.warning("geocode_city_failed", city=city, error=str(exc))
        return None

    async def is_outskirts_property(
        self,
        property_obj: Property,
        city: str,
        max_drive_time_min: float = 30,
    ) -> bool:
        """Whether a property is within the outskirts of a city.

        Prefers drive time (if a location service is configured); otherwise
        falls back to a straight-line radius (default 25 miles, or the
        drive-time budget converted to an approximate radius).
        """
        center = await self._city_center(city)
        if center is None:
            logger.debug("outskirts_no_center", city=city)
            return False

        prop_pt = (property_obj.lat, property_obj.lon)

        # Try drive time first.
        if self._location is not None:
            try:
                minutes = await self._location.drive_time_minutes(center, prop_pt)
                if minutes is not None:
                    return minutes <= max_drive_time_min
            except Exception as exc:
                logger.warning("drive_time_failed", error=str(exc))

        # Radius fallback.
        radius = max(
            _DEFAULT_RADIUS_MILES, max_drive_time_min * _MILES_PER_DRIVE_MIN
        )
        dist = haversine_miles(center, prop_pt)
        within = dist <= radius
        logger.debug(
            "outskirts_radius_check",
            city=city,
            dist=round(dist, 1),
            radius=radius,
            within=within,
        )
        return within

    async def identify_outskirts(
        self,
        properties: List[Property],
        city: str,
        max_drive_time_min: float = 30,
    ) -> List[Property]:
        """Return properties in the city's outskirts, annotated.

        Returns UnderpricedProperty-shaped objects? No — to keep the return
        type as Property (per spec) while still surfacing the flags, we set
        is_outskirts / drive_time on UnderpricedProperty only in scoring.
        Here we annotate via model_copy with extra context where possible.
        """
        center = await self._city_center(city)
        if center is None:
            logger.info("identify_outskirts_no_center", city=city)
            return []

        result: List[Property] = []
        for prop in properties:
            prop_pt = (prop.lat, prop.lon)
            minutes: Optional[float] = None
            if self._location is not None:
                try:
                    minutes = await self._location.drive_time_minutes(
                        center, prop_pt
                    )
                except Exception as exc:
                    logger.warning("drive_time_failed", error=str(exc))

            if minutes is not None:
                is_out = minutes <= max_drive_time_min
            else:
                radius = max(
                    _DEFAULT_RADIUS_MILES,
                    max_drive_time_min * _MILES_PER_DRIVE_MIN,
                )
                is_out = haversine_miles(center, prop_pt) <= radius

            if is_out:
                result.append(prop)

        logger.info(
            "identify_outskirts",
            city=city,
            candidates=len(properties),
            outskirts=len(result),
        )
        return result

    # -- comparables ------------------------------------------------------
    async def compute_comparable_price(
        self, property_obj: Property, area: str
    ) -> float:
        """Median price-per-acre of comparable listings in the area.

        Comparables share property_type and fall within +/-50% of this
        property's acreage. Falls back to the area median if no close
        comparables exist, then to the property's own ppa.
        """
        async with self._db.session() as session:
            repo = PropertyRepository(session)
            rows = await repo.get_by_area(area)

        lo, hi = property_obj.acres * 0.5, property_obj.acres * 1.5
        comps = [
            r.price_per_acre
            for r in rows
            if r.property_type == property_obj.property_type
            and lo <= r.acres <= hi
            and r.price_per_acre > 0
            and r.property_id != property_obj.property_id
        ]
        if comps:
            median = calculate_median(comps)
            logger.debug(
                "comparables",
                property_id=property_obj.property_id,
                comps=len(comps),
                median=round(median, 2),
            )
            return median

        # Fallbacks.
        all_ppa = [r.price_per_acre for r in rows if r.price_per_acre > 0]
        if all_ppa:
            return calculate_median(all_ppa)
        return property_obj.price_per_acre
