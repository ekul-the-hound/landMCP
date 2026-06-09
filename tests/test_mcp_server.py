"""Tests for the MCP server tools.

The server holds a module-level service container; the ``wired_server``
fixture injects a temp DB and mock/real services into it so tools can be
called directly (FastMCP's @tool decorator returns the wrapped function).
"""

from __future__ import annotations

import types
from unittest.mock import AsyncMock

import pytest

import servers.mcp_server as srv
from fastmcp.exceptions import ToolError
from models.property import (
    PropertyDetails,
    ScanConfig,
    SearchQuery,
)
from services.landcom_fetcher import LandcomFetcher, ScrapingError
from services.location_service import LocationService
from services.property_analyzer import PropertyAnalyzer
from tests.conftest import make_property


@pytest.fixture
async def wired_server(seeded_db):
    """Wire the server's service container to a seeded temp DB.

    Fetcher network calls are mocked per-test. Location routing is forced
    offline so outskirts logic uses the deterministic radius fallback.
    """
    loc = LocationService()
    loc._city_cache["tyler|"] = (32.35, -95.30)

    async def _no_route(self, *a, **k):
        return None

    loc.compute_drive_time = types.MethodType(_no_route, loc)

    fetcher = LandcomFetcher(apify_api_key="test-key")
    analyzer = PropertyAnalyzer(db=seeded_db, location_service=loc)

    s = srv._services
    s.db = seeded_db
    s.location = loc
    s.fetcher = fetcher
    s.analyzer = analyzer
    s._ready = True
    yield s


# -- search_area -----------------------------------------------------------
@pytest.mark.asyncio
async def test_search_area_success(wired_server):
    wired_server.fetcher.search_landcom = AsyncMock(
        return_value=[make_property("new1", 5500), make_property("new2", 4500)]
    )
    out = await srv.search_area(SearchQuery(area="Smith County", area_type="county"))
    assert out.total_count == 2
    assert {p.property_id for p in out.properties} == {"new1", "new2"}


@pytest.mark.asyncio
async def test_search_area_error_becomes_toolerror(wired_server):
    wired_server.fetcher.search_landcom = AsyncMock(
        side_effect=ScrapingError("site down")
    )
    with pytest.raises(ToolError):
        await srv.search_area(SearchQuery(area="X", area_type="city"))


# -- get_area_stats --------------------------------------------------------
@pytest.mark.asyncio
async def test_get_area_stats(wired_server):
    out = await srv.get_area_stats("Smith County", "residential_land")
    # residential ppas in seed: 5000,6000,7000,2000 -> avg 5000, sample 4
    assert out.stats.sample_size == 4
    assert out.stats.avg_price_per_acre == 5000.0


@pytest.mark.asyncio
async def test_get_area_stats_empty_area(wired_server):
    out = await srv.get_area_stats("Nonexistent County")
    assert out.stats.sample_size == 0
    assert out.stats.avg_price_per_acre == 0.0


# -- find_underpriced ------------------------------------------------------
@pytest.mark.asyncio
async def test_find_underpriced(wired_server):
    out = await srv.find_underpriced("Smith County", 1, 100, 0.20)
    # avg 5000, threshold 0.20 -> only p4 (2000) qualifies among residential
    assert [p.property_id for p in out.properties] == ["p4"]
    assert out.area_stats.avg_price_per_acre == 5000.0


@pytest.mark.asyncio
async def test_find_underpriced_sorted(wired_server):
    out = await srv.find_underpriced("Smith County", 1, 100, 0.0)
    scores = [p.underprice_score for p in out.properties]
    assert scores == sorted(scores, reverse=True)


# -- filter_outskirts ------------------------------------------------------
@pytest.mark.asyncio
async def test_filter_outskirts(wired_server):
    out = await srv.filter_outskirts("Tyler", 30, 5)
    # All Smith County seed rows are near Tyler; Dallas row is far.
    ids = {p.property_id for p in out.properties}
    assert "p6" not in ids  # Dallas, far away
    assert len(ids) >= 1


# -- get_property_details --------------------------------------------------
@pytest.mark.asyncio
async def test_get_property_details(wired_server):
    detail = PropertyDetails(
        **make_property("p1", 5000).model_dump(),
        description="Beautiful parcel",
        tax_history=[],
        price_history=[],
    )
    wired_server.fetcher.get_property_details = AsyncMock(return_value=detail)
    out = await srv.get_property_details("p1")
    assert out.property.description == "Beautiful parcel"


@pytest.mark.asyncio
async def test_get_property_details_error(wired_server):
    wired_server.fetcher.get_property_details = AsyncMock(
        side_effect=ScrapingError("404")
    )
    with pytest.raises(ToolError):
        await srv.get_property_details("missing")


# -- save_property + get_saved_properties ----------------------------------
@pytest.mark.asyncio
async def test_save_and_get_saved(wired_server):
    out = await srv.save_property("p4", notes="great deal")
    assert out.success is True
    assert out.saved_count == 1

    saved = await srv.get_saved_properties()
    assert len(saved.properties) == 1
    assert saved.properties[0].property_id == "p4"
    assert saved.properties[0].notes == "great deal"


@pytest.mark.asyncio
async def test_get_saved_empty(wired_server):
    out = await srv.get_saved_properties()
    assert out.properties == []


# -- get_candidates --------------------------------------------------------
@pytest.mark.asyncio
async def test_get_candidates_excludes_saved(wired_server):
    await srv.save_property("p4", notes="")
    out = await srv.get_candidates("Smith County")
    ids = {p.property_id for p in out.properties}
    assert "p4" not in ids


@pytest.mark.asyncio
async def test_get_candidates_all_areas(wired_server):
    out = await srv.get_candidates(None)
    # 6 seed rows, none saved
    assert len(out.properties) == 6


# -- get_map_markers -------------------------------------------------------
@pytest.mark.asyncio
async def test_get_map_markers(wired_server):
    await srv.save_property("p1", notes="")
    out = await srv.get_map_markers(["p1", "p4", "nonexistent"])
    # nonexistent is skipped
    assert len(out.markers) == 2
    by_id = {m.property_id: m for m in out.markers}
    assert by_id["p1"].is_saved is True
    assert by_id["p4"].is_saved is False
    assert "$" in by_id["p1"].label


@pytest.mark.asyncio
async def test_get_map_markers_empty_list(wired_server):
    out = await srv.get_map_markers([])
    assert out.markers == []


# -- run_area_scan ---------------------------------------------------------
@pytest.mark.asyncio
async def test_run_area_scan(wired_server):
    wired_server.fetcher.search_landcom = AsyncMock(
        return_value=[
            make_property("s1", 5000),
            make_property("s2", 2000),
        ]
    )
    cfg = ScanConfig(
        area_name="Smith County",
        area="Smith County",
        area_type="county",
        min_acres=1,
        max_acres=100,
        max_price=500000,
        discount_threshold=0.20,
        max_drive_time_min=30,
        schedule="daily",
    )
    out = await srv.run_area_scan("Smith County", cfg)
    assert out.result.properties_found == 2
    assert out.result.scan_id.startswith("scan-")
    assert out.result.config.area_name == "Smith County"
