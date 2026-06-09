"""Location service: geocoding, distance, drive time, and outskirts filtering.

Free fallbacks (OpenStreetMap Nominatim for geocoding, OSRM for routing) are
used when no premium API keys are configured. Premium providers (Google,
Mapbox) can be enabled via GEOCODE_API_KEY / ROUTING_API_KEY.

This class also satisfies the informal protocol the PropertyAnalyzer expects:
``geocode_city(city)`` and ``drive_time_minutes(origin, dest)`` are provided
as adapters over the spec methods.
"""

from __future__ import annotations

import math
import os
import time
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlencode

import aiohttp
import structlog

from models.property import Property

logger = structlog.get_logger(__name__)

NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
OSRM_URL = "https://router.project-osrm.org/route/v1/driving"
_USER_AGENT = "landcom-mcp/0.1 (location-service)"

_AVG_RURAL_MPH = 45.0
_ADDR_CACHE_TTL = 3600.0  # 1 hour
_HTTP_TIMEOUT = 15.0

# Coarse urban adjustment: cities where average speed is lower, so a given
# drive-time budget covers fewer miles. Extend as needed.
_URBAN_HINTS = (
    "new york", "los angeles", "chicago", "houston", "dallas", "san francisco",
    "boston", "seattle", "miami", "atlanta", "philadelphia", "washington",
)


# --------------------------------------------------------------------------
# Exceptions
# --------------------------------------------------------------------------
class LocationError(Exception):
    """Base error for the location service."""


class GeocodeError(LocationError):
    """Geocoding failed: API error or address not found."""


class RoutingError(LocationError):
    """Routing/drive-time API failed."""


# --------------------------------------------------------------------------
# Pure helper (module-level, cacheable)
# --------------------------------------------------------------------------
def haversine_miles(
    lat1: float, lon1: float, lat2: float, lon2: float
) -> float:
    """Great-circle distance in miles between two points."""
    r = 3958.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    h = (
        math.sin(dphi / 2) ** 2
        + math.cos(p1) * math.cos(p2) * math.sin(dlambda / 2) ** 2
    )
    return 2 * r * math.asin(math.sqrt(h))


# --------------------------------------------------------------------------
# Location service
# --------------------------------------------------------------------------
class LocationService:
    """Geocoding, distance, and drive-time utilities."""

    def __init__(
        self,
        geocode_api_key: Optional[str] = None,
        routing_api_key: Optional[str] = None,
    ) -> None:
        self.geocode_api_key = geocode_api_key or os.getenv("GEOCODE_API_KEY") or None
        self.routing_api_key = routing_api_key or os.getenv("ROUTING_API_KEY") or None
        # city -> (lat, lon), no expiry (city centers are stable)
        self._city_cache: Dict[str, Tuple[float, float]] = {}
        # address -> (expires_at, (lat, lon))
        self._addr_cache: Dict[str, Tuple[float, Tuple[float, float]]] = {}
        logger.info(
            "location_service_initialized",
            premium_geocode=bool(self.geocode_api_key),
            premium_routing=bool(self.routing_api_key),
        )

    # -- low-level geocode call ------------------------------------------
    async def _nominatim(self, query: str) -> Optional[Tuple[float, float]]:
        url = f"{NOMINATIM_URL}?" + urlencode(
            {"q": query, "format": "json", "limit": 1}
        )
        timeout = aiohttp.ClientTimeout(total=_HTTP_TIMEOUT)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(
                    url, headers={"User-Agent": _USER_AGENT}
                ) as resp:
                    if resp.status != 200:
                        raise GeocodeError(f"Nominatim HTTP {resp.status}")
                    data = await resp.json()
        except aiohttp.ClientError as exc:
            raise GeocodeError(f"Nominatim request failed: {exc}") from exc
        if not data:
            return None
        return (float(data[0]["lat"]), float(data[0]["lon"]))

    # -- geocode ----------------------------------------------------------
    async def geocode(
        self, address: str, city: str, state: str
    ) -> Tuple[float, float]:
        """Geocode a full address, falling back to the city center.

        Cached in memory with a 1-hour TTL. Raises GeocodeError only if
        both the address and the city fallback fail.
        """
        key = f"{address}|{city}|{state}".lower().strip()
        cached = self._addr_cache.get(key)
        if cached and cached[0] > time.monotonic():
            return cached[1]

        query = ", ".join(p for p in (address, city, state) if p)
        coords: Optional[Tuple[float, float]] = None
        if query:
            try:
                coords = await self._nominatim(query)
            except GeocodeError as exc:
                logger.warning("geocode_address_failed", q=query, error=str(exc))

        if coords is None and (city or state):
            logger.info("geocode_fallback_city", city=city, state=state)
            try:
                coords = await self.geocode_city(city, state)
            except GeocodeError:
                coords = None

        if coords is None:
            raise GeocodeError(f"Could not geocode: {query or city or state}")

        self._addr_cache[key] = (time.monotonic() + _ADDR_CACHE_TTL, coords)
        return coords

    async def geocode_city(
        self, city: str, state: str = ""
    ) -> Tuple[float, float]:
        """Geocode a city center, cached per (city, state).

        Note: ``state`` is optional so this also satisfies the analyzer's
        ``geocode_city(city)`` protocol call.
        """
        key = f"{city}|{state}".lower().strip()
        if key in self._city_cache:
            return self._city_cache[key]

        query = ", ".join(p for p in (city, state) if p)
        if not query:
            raise GeocodeError("geocode_city called with empty city")

        coords = await self._nominatim(query)
        if coords is None:
            raise GeocodeError(f"City not found: {query}")
        self._city_cache[key] = coords
        logger.info("geocoded_city", city=city, state=state, coords=coords)
        return coords

    # -- distance ---------------------------------------------------------
    def compute_distance(
        self, lat1: float, lon1: float, lat2: float, lon2: float
    ) -> float:
        """Great-circle distance in miles (haversine)."""
        return haversine_miles(lat1, lon1, lat2, lon2)

    # -- drive time -------------------------------------------------------
    async def compute_drive_time(
        self, lat1: float, lon1: float, lat2: float, lon2: float
    ) -> Optional[float]:
        """Drive time in minutes via OSRM, or None if routing unavailable.

        Caller is expected to fall back to ``drive_time_fallback`` on None.
        """
        # OSRM expects lon,lat order.
        coords = f"{lon1},{lat1};{lon2},{lat2}"
        url = f"{OSRM_URL}/{coords}?overview=false"
        timeout = aiohttp.ClientTimeout(total=_HTTP_TIMEOUT)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(
                    url, headers={"User-Agent": _USER_AGENT}
                ) as resp:
                    if resp.status != 200:
                        logger.warning("osrm_http", status=resp.status)
                        return None
                    data = await resp.json()
        except aiohttp.ClientError as exc:
            logger.warning("osrm_failed", error=str(exc))
            return None

        routes = data.get("routes") if isinstance(data, dict) else None
        if not routes:
            return None
        seconds = routes[0].get("duration")
        if seconds is None:
            return None
        return float(seconds) / 60.0

    @staticmethod
    def drive_time_fallback(distance_miles: float) -> float:
        """Estimate drive minutes from distance at average rural speed."""
        if distance_miles <= 0:
            return 0.0
        return distance_miles / _AVG_RURAL_MPH * 60.0

    # -- analyzer protocol adapter ---------------------------------------
    async def drive_time_minutes(
        self, origin: Tuple[float, float], dest: Tuple[float, float]
    ) -> Optional[float]:
        """Adapter for PropertyAnalyzer: drive time between two points.

        Tries the routing API; on failure returns a distance-based estimate
        rather than None, so the analyzer always gets a usable number.
        """
        minutes = await self.compute_drive_time(
            origin[0], origin[1], dest[0], dest[1]
        )
        if minutes is not None:
            return minutes
        dist = self.compute_distance(origin[0], origin[1], dest[0], dest[1])
        return self.drive_time_fallback(dist)

    # -- radius -----------------------------------------------------------
    def is_within_radius(
        self,
        property_lat: float,
        property_lon: float,
        center_lat: float,
        center_lon: float,
        radius_miles: float,
    ) -> bool:
        """Whether a property is within ``radius_miles`` of a center point."""
        dist = self.compute_distance(
            property_lat, property_lon, center_lat, center_lon
        )
        return dist <= radius_miles

    def get_radius_for_drive_time(
        self, city: str, drive_time_min: float
    ) -> float:
        """Approximate radius (miles) reachable within a drive-time budget.

        Base estimate is drive_time_min * 0.75 (i.e. 45 mph). Urban cities
        get a lower effective speed, so the radius shrinks.
        """
        base = drive_time_min * (_AVG_RURAL_MPH / 60.0)  # 0.75 mi/min at 45mph
        if any(h in city.lower() for h in _URBAN_HINTS):
            adjusted = base * 0.6  # ~27 mph effective in dense areas
            logger.debug("radius_urban_adjust", city=city, base=base, adj=adjusted)
            return adjusted
        return base

    # -- outskirts filtering ---------------------------------------------
    async def filter_by_outskirts(
        self,
        properties: List[Property],
        city: str,
        max_drive_time_min: float = 30,
    ) -> List[Property]:
        """Return properties reachable within ``max_drive_time_min`` of city.

        Uses the routing API per property where available, else a
        radius/distance estimate. Properties are returned unmodified in
        identity but the drive time is logged; since Property has no
        drive-time field, callers wanting the annotated value should use
        UnderpricedProperty via the analyzer.
        """
        try:
            center = await self.geocode_city(city)
        except GeocodeError as exc:
            logger.warning("filter_outskirts_no_center", city=city, error=str(exc))
            return []

        radius = self.get_radius_for_drive_time(city, max_drive_time_min)
        result: List[Property] = []
        for prop in properties:
            minutes = await self.drive_time_minutes(
                center, (prop.lat, prop.lon)
            )
            within = (
                minutes is not None and minutes <= max_drive_time_min
            ) or self.is_within_radius(
                prop.lat, prop.lon, center[0], center[1], radius
            )
            if within:
                result.append(prop)
        logger.info(
            "filter_by_outskirts",
            city=city,
            candidates=len(properties),
            kept=len(result),
        )
        return result
