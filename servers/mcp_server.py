"""FastMCP server exposing real-estate data tools across multiple sources.

Run with::

    python -m servers.mcp_server

The server ("real-estate-mcp") wires together the database, the Land.com
fetcher, the Crexi / LoopNet / CoStar scrapers, the analyzer, and the location
service. It exposes land tools (Land.com) alongside commercial tools (Crexi,
LoopNet) and market-statistics tools (CoStar). Every tool is wrapped so that
failures are logged with context and re-raised as ToolError, which MCP clients
render as a clean error rather than a stack trace.

Supported sources:

* Land.com — residential / recreational land listings
* Crexi.com — commercial: industrial, office
* LoopNet.com — commercial: industrial, office, retail, land
* CoStar.com — market statistics (vacancy, absorption, rent growth, comps)
"""

from __future__ import annotations

import asyncio
import functools
import json
import time
from datetime import datetime, timezone
from typing import List, Optional

import structlog
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from database.db import create_database, get_database
from database.models import CommercialPropertyModel, PropertyModel, ScanModel
from database.repositories import (
    CommercialPropertyRepository,
    PropertyRepository,
    SavedPropertyRepository,
    ScanRepository,
)
from models.commercial import CommercialProperty
from models.property import (
    MapMarker,
    Property,
    SavedProperty,
    ScanConfig,
    ScanResult,
    SearchQuery,
)
from models.schemas import (
    FindUnderpricedOutput,
    GetAreaStatsOutput,
    GetCandidatesOutput,
    GetMapMarkersOutput,
    GetPropertyDetailsOutput,
    GetSavedPropertiesOutput,
    RunAreaScanOutput,
    SavePropertyOutput,
    SearchAreaOutput,
    FilterOutskirtsOutput,
    SearchCREOutput,
    GetMarketDataOutput,
    GetCREPropertyDetailsOutput,
    SearchAllRealEstateOutput,
    GetCRECandidatesOutput,
)
from services.landcom_fetcher import FetcherError, LandcomFetcher
from services.crexi_scraper import CrexiScraper, CrexiError
from services.loopnet_scraper import LoopNetScraper, LoopNetError
from services.costar_scraper import CostarScraper, CostarError
from services.location_service import LocationService
from services.property_analyzer import PropertyAnalyzer
from utils.logging import setup_logging

logger = structlog.get_logger(__name__)

SERVER_DESCRIPTION = (
    "Real estate data MCP for Land.com, Crexi, LoopNet, and Costar"
)

mcp = FastMCP(
    name="real-estate-mcp",
    version="1.0.0",
    instructions=SERVER_DESCRIPTION,
)


# --------------------------------------------------------------------------
# Service container
# --------------------------------------------------------------------------
class _Services:
    """Lazily-initialized singletons shared across tool calls."""

    def __init__(self) -> None:
        self.db = None
        self.fetcher: Optional[LandcomFetcher] = None
        self.analyzer: Optional[PropertyAnalyzer] = None
        self.location: Optional[LocationService] = None
        self.crexi: Optional[CrexiScraper] = None
        self.loopnet: Optional[LoopNetScraper] = None
        self.costar: Optional[CostarScraper] = None
        self._ready = False

    async def init(self) -> None:
        if self._ready:
            return
        setup_logging()
        self.db = await create_database()
        self.location = LocationService()
        self.fetcher = LandcomFetcher()
        self.crexi = CrexiScraper()
        self.loopnet = LoopNetScraper()
        self.costar = CostarScraper()
        self.analyzer = PropertyAnalyzer(db=self.db, location_service=self.location)
        self._ready = True
        logger.info("services_initialized")

    async def shutdown(self) -> None:
        if self.costar is not None:
            await self.costar.close()
        if self.db is not None:
            await self.db.close()
        logger.info("services_shutdown")


_services = _Services()


async def _svc() -> _Services:
    """Return the initialized service container."""
    if not _services._ready:
        await _services.init()
    return _services


# --------------------------------------------------------------------------
# Persistence helpers
# --------------------------------------------------------------------------
def _property_to_row(p: Property) -> PropertyModel:
    # Helper: serialize a list of pydantic sub-models (or dicts) to JSON, or None.
    def _dump_list(value):
        if not value:
            return None
        out = []
        for item in value:
            if hasattr(item, "model_dump"):
                out.append(item.model_dump())
            else:
                out.append(item)
        return json.dumps(out)

    def _dump_obj(value):
        if value is None:
            return None
        if hasattr(value, "model_dump"):
            return json.dumps(value.model_dump())
        return json.dumps(value)

    # getattr with default: lite Property lacks the PropertyFull-only fields.
    g = lambda name: getattr(p, name, None)  # noqa: E731

    return PropertyModel(
        property_id=p.property_id,
        price=p.price,
        acres=p.acres,
        price_per_acre=p.price_per_acre,
        lat=p.lat,
        lon=p.lon,
        address=p.address,
        city=p.city,
        state=p.state,
        zip_code=p.zip_code,
        listing_url=p.listing_url,
        broker_name=p.broker_name,
        broker_phone=p.broker_phone,
        amenities=json.dumps(p.amenities),
        images=json.dumps(p.images),
        boundary_polygon=json.dumps(p.boundary_polygon)
        if p.boundary_polygon is not None
        else None,
        utilities=p.utilities,
        zoning=p.zoning,
        year_built=p.year_built,
        lot_shape=p.lot_shape,
        property_type=p.property_type,
        found_date=p.found_date,
        area_name=p.area_name,
        # -- new lite scalar fields --
        title=g("title"),
        price_display=g("price_display"),
        short_price=g("short_price"),
        price_change_amount=g("price_change_amount"),
        price_change_percentage=g("price_change_percentage"),
        acres_display=g("acres_display"),
        beds=g("beds"),
        baths=g("baths"),
        half_baths=g("half_baths"),
        home_sqft=g("home_sqft"),
        property_types=g("property_types"),
        property_type_bitmask=g("property_type_bitmask"),
        status=g("status"),
        has_house=g("has_house"),
        listing_level=g("listing_level"),
        county=g("county"),
        state_abbreviation=g("state_abbreviation"),
        lake=g("lake"),
        region_name=g("region_name"),
        image_count=g("image_count"),
        has_video=g("has_video"),
        has_virtual_tour=g("has_virtual_tour"),
        # -- PropertyFull-only scalar fields (None on a lite Property) --
        laf_property_id=g("laf_property_id"),
        lw_property_id=g("lw_property_id"),
        mls_id=g("mls_id"),
        parcel_id=g("parcel_id"),
        geocode_accuracy=g("geocode_accuracy"),
        account_id=g("account_id"),
        seller_id=g("seller_id"),
        insert_date=g("insert_date"),
        listing_date=g("listing_date"),
        last_updated=g("last_updated"),
        broker_company=g("broker_company"),
        broker_url=g("broker_url"),
        broker_website=g("broker_website"),
        broker_email=g("broker_email"),
        broker_license=g("broker_license"),
        broker_city=g("broker_city"),
        broker_state=g("broker_state"),
        has_custom_map=g("has_custom_map"),
        description=g("description"),
        executive_summary=g("executive_summary"),
        directions=g("directions"),
        external_link=g("external_link"),
        disclaimer=g("disclaimer"),
        third_party_map_url=g("third_party_map_url"),
        is_diamond=g("is_diamond"),
        is_platinum=g("is_platinum"),
        is_gold=g("is_gold"),
        is_showcase=g("is_showcase"),
        is_irrigated=g("is_irrigated"),
        is_list_hub_listing=g("is_list_hub_listing"),
        auction_is_online_only=g("auction_is_online_only"),
        auction_id=g("auction_id"),
        auction_title=g("auction_title"),
        auction_start_date=g("auction_start_date"),
        auction_end_date=g("auction_end_date"),
        auction_bidding_url=g("auction_bidding_url"),
        auction_info_url=g("auction_info_url"),
        auction_address=g("auction_address"),
        auction_city=g("auction_city"),
        auction_state=g("auction_state"),
        auction_timezone=g("auction_timezone"),
        # -- phones flattened --
        phones_office=g("phones").office if g("phones") else None,
        phones_cell=g("phones").cell if g("phones") else None,
        phones_fax=g("phones").fax if g("phones") else None,
        phones_toll_free=g("phones").toll_free if g("phones") else None,
        phones_preferred=g("phones").preferred if g("phones") else None,
        phones_listing=g("phones").listing if g("phones") else None,
        # -- nested objects as JSON --
        price_history_json=_dump_list(g("price_history")),
        highlights_json=_dump_list(g("highlights")),
        media_json=_dump_obj(g("media")),
        social_media_json=_dump_obj(g("social_media")),
        broker_media_json=_dump_obj(g("broker_media")),
        attachments_json=_dump_list(g("attachments")),
        uploaded_seller_files_json=_dump_obj(g("uploaded_seller_files")),
        land_star_awards_json=_dump_list(g("land_star_awards")),
    )


def _row_to_property(row: PropertyModel) -> Property:
    def _loads(text, default):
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
        # -- new lite scalar fields (read back if stored) --
        title=getattr(row, "title", None),
        price_display=getattr(row, "price_display", None),
        short_price=getattr(row, "short_price", None),
        price_change_amount=getattr(row, "price_change_amount", None),
        price_change_percentage=getattr(row, "price_change_percentage", None),
        acres_display=getattr(row, "acres_display", None),
        beds=getattr(row, "beds", None),
        baths=getattr(row, "baths", None),
        half_baths=getattr(row, "half_baths", None),
        home_sqft=getattr(row, "home_sqft", None),
        property_types=getattr(row, "property_types", None),
        property_type_bitmask=getattr(row, "property_type_bitmask", None),
        status=getattr(row, "status", None),
        has_house=getattr(row, "has_house", None),
        listing_level=getattr(row, "listing_level", None),
        county=getattr(row, "county", None),
        state_abbreviation=getattr(row, "state_abbreviation", None),
        zip=getattr(row, "zip_code", None) or None,
        lake=getattr(row, "lake", None),
        region_name=getattr(row, "region_name", None),
        image_count=getattr(row, "image_count", None),
        has_video=getattr(row, "has_video", None),
        has_virtual_tour=getattr(row, "has_virtual_tour", None),
    )


async def _store_properties(props: List[Property]) -> None:
    """Upsert a batch of properties into the database."""
    if not props:
        return
    svc = await _svc()
    async with svc.db.session() as session:
        repo = PropertyRepository(session)
        for p in props:
            existing = await repo.get_by_id(p.property_id)
            if existing is None:
                await repo.add(_property_to_row(p))
            else:
                row = _property_to_row(p)
                row.id = existing.id
                await repo.update(row)


def _commercial_to_row(
    p: CommercialProperty, area_name: Optional[str] = None
) -> CommercialPropertyModel:
    """Convert a CommercialProperty into its ORM row (row_key = source:id)."""
    return CommercialPropertyModel(
        row_key=CommercialPropertyRepository.row_key(p.source, p.property_id),
        property_id=p.property_id,
        source=p.source,
        price=p.price,
        listing_url=p.listing_url,
        square_feet=p.square_feet,
        price_per_sf=p.price_per_sf,
        acres=p.acres,
        price_per_acre=p.price_per_acre,
        cap_rate=p.cap_rate,
        noi=p.noi,
        year_built=p.year_built,
        address=p.address,
        city=p.city,
        state=p.state,
        zip_code=p.zip_code,
        lat=p.lat,
        lon=p.lon,
        broker_name=p.broker_name,
        broker_phone=p.broker_phone,
        property_type=p.property_type,
        sub_type=p.sub_type,
        title=p.title,
        status=p.status,
        images=json.dumps(p.images or []),
        area_name=area_name,
        found_date=p.found_date,
    )


def _row_to_commercial(row: CommercialPropertyModel) -> CommercialProperty:
    """Convert a stored commercial row back into a CommercialProperty."""
    try:
        images = json.loads(row.images) if row.images else []
    except (ValueError, TypeError):
        images = []
    return CommercialProperty(
        property_id=row.property_id,
        price=row.price,
        listing_url=row.listing_url,
        square_feet=row.square_feet,
        price_per_sf=row.price_per_sf,
        acres=row.acres,
        price_per_acre=row.price_per_acre,
        cap_rate=row.cap_rate,
        noi=row.noi,
        year_built=row.year_built,
        address=row.address,
        city=row.city,
        state=row.state,
        zip_code=row.zip_code,
        lat=row.lat,
        lon=row.lon,
        broker_name=row.broker_name,
        broker_phone=row.broker_phone,
        property_type=row.property_type,
        sub_type=row.sub_type,
        title=row.title,
        status=row.status,
        images=images,
        source=row.source,
        found_date=row.found_date,
    )


async def _store_commercial(
    props: List[CommercialProperty], area_name: Optional[str] = None
) -> None:
    """Upsert a batch of commercial listings, keyed on (source, property_id).

    No cross-source dedup: a listing on both Crexi and LoopNet is stored as two
    rows so price discrepancies stay visible. Storage failures are swallowed
    (logged) so a DB hiccup never fails an otherwise-successful search.
    """
    if not props:
        return
    try:
        svc = await _svc()
        async with svc.db.session() as session:
            repo = CommercialPropertyRepository(session)
            for p in props:
                await repo.upsert(_commercial_to_row(p, area_name=area_name))
    except Exception as exc:  # storage is best-effort; don't fail the search
        logger.warning("commercial_store_failed", error=str(exc))


# --------------------------------------------------------------------------
# Tool wrapper: timing + error handling
# --------------------------------------------------------------------------
def tool_handler(func):
    """Wrap a tool coroutine with timing and uniform error handling."""

    @functools.wraps(func)
    async def wrapper(*args, **kwargs):
        name = func.__name__
        start = time.monotonic()
        logger.info("tool_call", tool=name)
        try:
            result = await func(*args, **kwargs)
            logger.info(
                "tool_done", tool=name, elapsed=round(time.monotonic() - start, 3)
            )
            return result
        except ToolError:
            raise
        except FetcherError as exc:
            logger.exception("tool_fetch_error", tool=name)
            raise ToolError(f"{name}: data source error: {exc}") from exc
        except (CrexiError, LoopNetError, CostarError) as exc:
            logger.exception("tool_scraper_error", tool=name)
            raise ToolError(f"{name}: CRE data source error: {exc}") from exc
        except Exception as exc:
            logger.exception("tool_error", tool=name)
            raise ToolError(f"{name}: {exc}") from exc

    return wrapper


# --------------------------------------------------------------------------
# Tools
# --------------------------------------------------------------------------
@mcp.tool()
@tool_handler
async def search_area(query: SearchQuery) -> SearchAreaOutput:
    """Searches Land.com for residential land properties.

    Fetches listings via the configured data source (Apify or scraping),
    stores them in the local database, and returns the normalized results.

    Args:
        query: Search parameters (area, acreage/price bounds, types).
    Returns:
        SearchAreaOutput with the matched properties and a total count.
    """
    svc = await _svc()
    props = await svc.fetcher.search_landcom(query)
    await _store_properties(props)
    return SearchAreaOutput(properties=props, total_count=len(props))


@mcp.tool()
@tool_handler
async def get_area_stats(
    area: str, property_type: str = "residential_land"
) -> GetAreaStatsOutput:
    """Computes stats for Land.com land properties.

    Returns mean, median, min, max, standard deviation, and sample size for
    the given property type. Results are cached for one hour.

    Args:
        area: Area name (county, city, or region).
        property_type: Listing type to filter on.
    Returns:
        GetAreaStatsOutput with the computed AreaStats.
    """
    svc = await _svc()
    stats = await svc.analyzer.compute_area_stats(area, property_type)
    return GetAreaStatsOutput(stats=stats)


@mcp.tool()
@tool_handler
async def find_underpriced(
    area: str,
    min_acres: float,
    max_acres: float,
    discount_threshold: float = 0.20,
) -> FindUnderpricedOutput:
    """Find listings priced below the area average for their acreage band.

    Scores each in-range property against the area average price-per-acre
    and returns those at least ``discount_threshold`` below it, sorted by
    underprice score (highest first).

    Args:
        area: Area name to search.
        min_acres: Minimum acreage (inclusive).
        max_acres: Maximum acreage (inclusive).
        discount_threshold: Minimum discount as a fraction (0.20 = 20%).
    Returns:
        FindUnderpricedOutput with scored properties and the area stats.
    """
    svc = await _svc()
    props = await svc.analyzer.find_underpriced(
        area, min_acres, max_acres, discount_threshold
    )
    stats = await svc.analyzer.compute_area_stats(area)
    return FindUnderpricedOutput(properties=props, area_stats=stats)


@mcp.tool()
@tool_handler
async def filter_outskirts(
    city: str, max_drive_time_min: int = 30, min_acres: float = 5
) -> FilterOutskirtsOutput:
    """Return larger parcels within a drive-time radius of a city.

    Pulls candidate properties near the city from the database, keeps those
    of at least ``min_acres``, and filters to those reachable within
    ``max_drive_time_min`` minutes.

    Args:
        city: City whose outskirts to search.
        max_drive_time_min: Maximum drive time in minutes.
        min_acres: Minimum acreage to include.
    Returns:
        FilterOutskirtsOutput with the matching properties.
    """
    svc = await _svc()
    async with svc.db.session() as session:
        repo = PropertyRepository(session)
        rows = await repo.get_by_area(city)
    candidates = [
        _row_to_property(r) for r in rows if r.acres >= min_acres
    ]
    props = await svc.location.filter_by_outskirts(
        candidates, city, float(max_drive_time_min)
    )
    return FilterOutskirtsOutput(properties=props)


@mcp.tool()
@tool_handler
async def get_property_details(property_id: str) -> GetPropertyDetailsOutput:
    """Fetch full details for a single property.

    Fetches the detail page via the data source. (The current schema stores
    summary rows; full detail fields are retrieved live.)

    Args:
        property_id: The Land.com property identifier.
    Returns:
        GetPropertyDetailsOutput with the PropertyDetails.
    """
    svc = await _svc()
    details = await svc.fetcher.get_property_details(property_id)
    return GetPropertyDetailsOutput(property=details)


@mcp.tool()
@tool_handler
async def run_area_scan(area: str, config: ScanConfig) -> RunAreaScanOutput:
    """Run an automated scan of an area and record the result.

    Executes a search using the scan config, counts underpriced and
    outskirts properties, persists a scan record, and returns the summary.

    Args:
        area: Area to scan.
        config: ScanConfig controlling acreage, price, and thresholds.
    Returns:
        RunAreaScanOutput with the ScanResult.
    """
    svc = await _svc()
    start = time.monotonic()

    query = SearchQuery(
        area=area,
        min_acres=config.min_acres,
        max_acres=config.max_acres,
        max_price=config.max_price,
        area_type=config.area_type,
        max_drive_time_min=config.max_drive_time_min,
    )
    props = await svc.fetcher.search_landcom(query)
    await _store_properties(props)

    underpriced = await svc.analyzer.find_underpriced(
        area, config.min_acres, config.max_acres, config.discount_threshold
    )
    outskirts_count = 0
    if config.max_drive_time_min:
        outs = await svc.location.filter_by_outskirts(
            props, config.area, config.max_drive_time_min
        )
        outskirts_count = len(outs)

    duration = time.monotonic() - start
    scan_id = f"scan-{int(time.time())}-{area.lower().replace(' ', '-')}"
    result = ScanResult(
        scan_id=scan_id,
        area_name=config.area_name,
        properties_found=len(props),
        underpriced_count=len(underpriced),
        outskirts_count=outskirts_count,
        timestamp=datetime.now(timezone.utc),
        duration_seconds=round(duration, 3),
        config=config,
        properties=props,
    )

    async with svc.db.session() as session:
        scans = ScanRepository(session)
        await scans.add(
            ScanModel(
                scan_id=result.scan_id,
                area_name=result.area_name,
                properties_found=result.properties_found,
                underpriced_count=result.underpriced_count,
                outskirts_count=result.outskirts_count,
                timestamp=result.timestamp,
                duration_seconds=result.duration_seconds,
                config=config.model_dump_json(),
            )
        )
    return RunAreaScanOutput(result=result)


@mcp.tool()
@tool_handler
async def save_property(property_id: str, notes: str = "") -> SavePropertyOutput:
    """Save (favorite) a property with optional notes.

    Args:
        property_id: The property to save.
        notes: Free-text notes to attach.
    Returns:
        SavePropertyOutput with success flag and total saved count.
    """
    svc = await _svc()
    async with svc.db.session() as session:
        saved_repo = SavedPropertyRepository(session)
        await saved_repo.add(property_id, notes)
        all_saved = await saved_repo.get_all()
    return SavePropertyOutput(success=True, saved_count=len(all_saved))


@mcp.tool()
@tool_handler
async def get_saved_properties() -> GetSavedPropertiesOutput:
    """List all saved properties with their full property data.

    Returns:
        GetSavedPropertiesOutput with saved properties (notes + property).
    """
    svc = await _svc()
    out: List[SavedProperty] = []
    async with svc.db.session() as session:
        saved_repo = SavedPropertyRepository(session)
        prop_repo = PropertyRepository(session)
        saved_rows = await saved_repo.get_all()
        for s in saved_rows:
            prow = await prop_repo.get_by_id(s.property_id)
            if prow is None:
                logger.warning("saved_missing_property", property_id=s.property_id)
                continue
            out.append(
                SavedProperty(
                    property_id=s.property_id,
                    saved_date=s.saved_date,
                    notes=s.notes or "",
                    property=_row_to_property(prow),
                )
            )
    return GetSavedPropertiesOutput(properties=out)


@mcp.tool()
@tool_handler
async def get_candidates(area: Optional[str] = None) -> GetCandidatesOutput:
    """Return scored candidate properties, optionally filtered to an area.

    Pulls properties (optionally for one area), scores each for underpricing
    against its area average, and returns them sorted by score.

    Args:
        area: Optional area filter.
    Returns:
        GetCandidatesOutput with scored properties.
    """
    svc = await _svc()
    async with svc.db.session() as session:
        prop_repo = PropertyRepository(session)
        saved_repo = SavedPropertyRepository(session)
        rows = (
            await prop_repo.get_by_area(area)
            if area
            else await prop_repo.get_all()
        )
        saved_ids = {s.property_id for s in await saved_repo.get_all()}

    candidates = [_row_to_property(r) for r in rows if r.property_id not in saved_ids]
    scored = []
    # Group scoring by area name to reuse stats.
    for prop in candidates:
        stats = await svc.analyzer.compute_area_stats(
            prop.area_name or prop.city or (area or ""), prop.property_type
        )
        scored.append(svc.analyzer.score_underpricing(prop, stats))
    scored.sort(key=lambda p: p.underprice_score, reverse=True)
    return GetCandidatesOutput(properties=scored)


@mcp.tool()
@tool_handler
async def get_map_markers(property_ids: List[str]) -> GetMapMarkersOutput:
    """Build map markers for a set of property IDs.

    Each marker includes price/acreage summary, the underprice score
    (computed against the property's area), and a saved flag.

    Args:
        property_ids: Property IDs to render.
    Returns:
        GetMapMarkersOutput with one marker per found property.
    """
    svc = await _svc()
    markers: List[MapMarker] = []
    async with svc.db.session() as session:
        prop_repo = PropertyRepository(session)
        saved_repo = SavedPropertyRepository(session)
        saved_ids = {s.property_id for s in await saved_repo.get_all()}
        for pid in property_ids:
            row = await prop_repo.get_by_id(pid)
            if row is None:
                logger.warning("marker_missing_property", property_id=pid)
                continue
            prop = _row_to_property(row)
            stats = await svc.analyzer.compute_area_stats(
                prop.area_name or prop.city or "", prop.property_type
            )
            scored = svc.analyzer.score_underpricing(prop, stats)
            markers.append(
                MapMarker(
                    property_id=prop.property_id,
                    lat=prop.lat,
                    lon=prop.lon,
                    price=prop.price,
                    acres=prop.acres,
                    price_per_acre=prop.price_per_acre,
                    label=f"${prop.price:,.0f} | {prop.acres:g} ac",
                    underprice_score=scored.underprice_score,
                    is_saved=prop.property_id in saved_ids,
                    is_outskirts=False,
                )
            )
    return GetMapMarkersOutput(markers=markers)


# --------------------------------------------------------------------------
# Commercial real-estate (CRE) tools
# --------------------------------------------------------------------------
# Valid CRE property types accepted by the search tools.
_CRE_PROPERTY_TYPES = {"industrial", "office", "retail", "land"}


async def _search_crexi(
    svc: "_Services",
    area: str,
    property_type: str,
    min_sf: float,
    max_sf: float,
    max_price: float,
) -> List:
    """Run the appropriate Crexi search for a property type.

    Crexi exposes dedicated industrial / office / retail / land methods, each
    mapping to a concrete call. For land, the sf bounds are reused as acreage
    bounds. Any unrecognized type falls back to the office search as the closest
    generic commercial path.
    """
    if property_type == "industrial":
        return await svc.crexi.search_industrial(area, min_sf, max_sf, max_price)
    if property_type == "office":
        return await svc.crexi.search_office(area, min_sf, max_sf, max_price)
    if property_type == "retail":
        return await svc.crexi.search_retail(area, min_sf, max_sf, max_price)
    if property_type == "land":
        # Crexi land search is acreage-based; reuse min_sf/max_sf as acre bounds.
        return await svc.crexi.search_land(area, min_sf, max_sf, max_price)
    # Unknown type: use office search as the closest generic commercial path.
    return await svc.crexi.search_office(area, min_sf, max_sf, max_price)


@mcp.tool()
@tool_handler
async def search_cre(
    area: str,
    property_type: str,
    min_sf: float,
    max_sf: float,
    max_price: float,
) -> SearchCREOutput:
    """Searches Crexi + LoopNet for commercial properties (industrial, office, retail).

    Queries both sources concurrently and combines their listings. If one source
    fails, the other's results are still returned (with that source omitted from
    ``sources``); if both fail, the underlying error propagates as a ToolError.

    Args:
        area: Location string (city, "City, ST", county, or ZIP).
        property_type: One of "industrial", "office", "retail", "land".
        min_sf: Minimum building square footage (acreage bound for land).
        max_sf: Maximum building square footage.
        max_price: Maximum asking price in USD.
    Returns:
        SearchCREOutput with the merged commercial properties, total count, and
        the list of sources that returned successfully.
    """
    if property_type not in _CRE_PROPERTY_TYPES:
        raise ToolError(
            f"search_cre: property_type must be one of "
            f"{sorted(_CRE_PROPERTY_TYPES)}, got {property_type!r}"
        )
    svc = await _svc()

    crexi_task = asyncio.create_task(
        _search_crexi(svc, area, property_type, min_sf, max_sf, max_price)
    )
    loopnet_task = asyncio.create_task(
        svc.loopnet.search_commercial(
            area, property_type, min_sf, max_sf, max_price
        )
    )
    results = await asyncio.gather(
        crexi_task, loopnet_task, return_exceptions=True
    )

    merged: List = []
    sources: List[str] = []
    for source_name, result in zip(("crexi", "loopnet"), results):
        if isinstance(result, Exception):
            logger.warning(
                "cre_source_failed", source=source_name, error=str(result)
            )
            continue
        merged.extend(result)
        sources.append(source_name)

    if not sources:
        # Both sources failed: surface the first error.
        first_err = next(r for r in results if isinstance(r, Exception))
        raise ToolError(f"search_cre: all sources failed: {first_err}")

    await _store_commercial(merged, area_name=area)
    return SearchCREOutput(
        properties=merged, total_count=len(merged), sources=sources
    )


@mcp.tool()
@tool_handler
async def get_market_data(area: str, property_type: str) -> GetMarketDataOutput:
    """Fetches market data from Costar for commercial properties.

    Returns the full MarketStats model plus the headline metrics promoted to
    top-level fields for convenience.

    Args:
        area: Metro / submarket name (e.g. "Dallas-Fort Worth").
        property_type: "industrial", "office", "retail", "land", ...
    Returns:
        GetMarketDataOutput with the MarketStats and promoted headline metrics.
    """
    svc = await _svc()
    stats = await svc.costar.get_market_stats(area, property_type)
    return GetMarketDataOutput(
        market_stats=stats,
        vacancy_rate=stats.vacancy_rate,
        absorption_rate=stats.absorption_rate,
        rent_growth_1yr=stats.rent_growth_1yr,
        rent_growth_3yr=stats.rent_growth_3yr,
        rent_growth_5yr=stats.rent_growth_5yr,
        asking_rent_avg=stats.asking_rent_avg,
        available_space_sf=stats.available_space,
    )


@mcp.tool()
@tool_handler
async def get_cre_property_details(
    property_id: str, source: str
) -> GetCREPropertyDetailsOutput:
    """Fetch full details for a commercial property from Crexi or LoopNet.

    The scrapers fetch detail pages by URL; ``property_id`` may be either a full
    listing URL or a bare id, in which case the canonical source URL is built
    from it.

    Args:
        property_id: A listing URL or bare listing id for the chosen source.
        source: "crexi" or "loopnet".
    Returns:
        GetCREPropertyDetailsOutput with the CommercialPropertyDetail.
    """
    svc = await _svc()
    src = source.strip().lower()
    if src == "crexi":
        url = (
            property_id
            if property_id.startswith("http")
            else f"https://www.crexi.com/properties/{property_id}"
        )
        detail = await svc.crexi.get_property_details(url)
    elif src == "loopnet":
        url = (
            property_id
            if property_id.startswith("http")
            else f"https://www.loopnet.com/Listing/{property_id}"
        )
        detail = await svc.loopnet.get_property_details(url)
    else:
        raise ToolError(
            f"get_cre_property_details: source must be 'crexi' or 'loopnet', "
            f"got {source!r}"
        )
    return GetCREPropertyDetailsOutput(property=detail)


@mcp.tool()
@tool_handler
async def search_all_real_estate(
    area: str,
    min_sf: float,
    max_sf: float,
    max_price: float,
    min_acres: Optional[float] = None,
    max_acres: Optional[float] = None,
) -> SearchAllRealEstateOutput:
    """Searches Land.com + Crexi + LoopNet for all property types.

    Runs the Land.com land search and the commercial searches (industrial +
    office across Crexi and LoopNet) concurrently, returning land and commercial
    listings separately. Sources that fail are omitted from ``sources`` rather
    than failing the whole call, unless every source fails.

    Land and commercial use different size units, so they take separate bounds:
    the commercial search is filtered by square footage (``min_sf``/``max_sf``)
    while the Land.com search is filtered by acreage (``min_acres``/``max_acres``).
    Acreage bounds are optional; when omitted, land is constrained by price only.

    Args:
        area: Location string to search across all sources.
        min_sf: Minimum building square footage for the commercial search.
        max_sf: Maximum building square footage for the commercial search.
        max_price: Maximum asking price in USD (applies to all sources).
        min_acres: Minimum acreage for the Land.com search (optional).
        max_acres: Maximum acreage for the Land.com search (optional).
    Returns:
        SearchAllRealEstateOutput with land_properties, commercial_properties,
        a combined total_count, and the list of successful sources.
    """
    svc = await _svc()

    # Land.com is acreage-based; pass acreage bounds through (SearchQuery requires
    # acreage values to be > 0, so only forward positive bounds).
    land_kwargs = {"area": area, "max_price": max_price, "area_type": "city"}
    if min_acres is not None and min_acres > 0:
        land_kwargs["min_acres"] = min_acres
    if max_acres is not None and max_acres > 0:
        land_kwargs["max_acres"] = max_acres
    land_query = SearchQuery(**land_kwargs)

    async def _land() -> List[Property]:
        props = await svc.fetcher.search_landcom(land_query)
        await _store_properties(props)
        return props

    async def _commercial_crexi() -> List:
        out: List = []
        for ptype in ("industrial", "office"):
            out.extend(
                await svc.crexi.search_industrial(area, min_sf, max_sf, max_price)
                if ptype == "industrial"
                else await svc.crexi.search_office(area, min_sf, max_sf, max_price)
            )
        return out

    async def _commercial_loopnet() -> List:
        out: List = []
        for ptype in ("industrial", "office"):
            out.extend(
                await svc.loopnet.search_commercial(
                    area, ptype, min_sf, max_sf, max_price
                )
            )
        return out

    land_res, crexi_res, loopnet_res = await asyncio.gather(
        _land(), _commercial_crexi(), _commercial_loopnet(), return_exceptions=True
    )

    sources: List[str] = []
    land_props: List[Property] = []
    commercial: List = []

    if isinstance(land_res, Exception):
        logger.warning("all_re_landcom_failed", error=str(land_res))
    else:
        land_props = land_res
        sources.append("landcom")

    for source_name, result in (("crexi", crexi_res), ("loopnet", loopnet_res)):
        if isinstance(result, Exception):
            logger.warning(
                "all_re_source_failed", source=source_name, error=str(result)
            )
            continue
        commercial.extend(result)
        sources.append(source_name)

    if not sources:
        first_err = next(
            r
            for r in (land_res, crexi_res, loopnet_res)
            if isinstance(r, Exception)
        )
        raise ToolError(f"search_all_real_estate: all sources failed: {first_err}")

    await _store_commercial(commercial, area_name=area)
    return SearchAllRealEstateOutput(
        land_properties=land_props,
        commercial_properties=commercial,
        total_count=len(land_props) + len(commercial),
        sources=sources,
    )


@mcp.tool()
@tool_handler
async def get_cre_candidates(
    area: Optional[str] = None, source: Optional[str] = None
) -> GetCRECandidatesOutput:
    """Return previously-found commercial listings stored from past searches.

    The commercial equivalent of ``get_candidates`` for land: it reads the
    listings that ``search_cre`` / ``search_all_real_estate`` persisted, without
    hitting Crexi or LoopNet again. Optionally filter by ``area`` (the area a
    listing was found under) and/or ``source`` ("crexi" or "loopnet").

    Args:
        area: Restrict to listings stored under this area name (optional).
        source: Restrict to one source, "crexi" or "loopnet" (optional).
    Returns:
        GetCRECandidatesOutput with the stored commercial properties and count.
    """
    svc = await _svc()
    async with svc.db.session() as session:
        repo = CommercialPropertyRepository(session)
        if area is not None:
            rows = await repo.get_by_area(area)
        elif source is not None:
            rows = await repo.get_by_source(source.strip().lower())
        else:
            rows = await repo.get_all()
        # When both filters are supplied, apply source as a secondary filter.
        if area is not None and source is not None:
            rows = [r for r in rows if r.source == source.strip().lower()]
        props = [_row_to_commercial(r) for r in rows]
    return GetCRECandidatesOutput(properties=props, total_count=len(props))


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------
def main() -> None:
    """Initialize services and run the MCP server over stdio."""
    setup_logging()
    try:
        asyncio.run(_services.init())
    except Exception:
        logger.exception("startup_failed")
        raise
    try:
        mcp.run()  # stdio transport
    finally:
        try:
            asyncio.run(_services.shutdown())
        except Exception:
            logger.exception("shutdown_failed")


if __name__ == "__main__":
    main()