"""Tests for the CRE MCP tools wired into servers.mcp_server.

The four new tools are tested by calling the (undecorated-behavior) tool
coroutines directly with the shared service container stubbed so that the
Crexi / LoopNet / CoStar scrapers and the Land.com fetcher are mocked. No real
network or database I/O occurs.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

import servers.mcp_server as srv
from fastmcp.exceptions import ToolError
from models.commercial import CommercialProperty, CommercialPropertyDetail, MarketStats
from services.crexi_scraper import CrexiScraper
from services.loopnet_scraper import LoopNetScraper


# -- fixtures --------------------------------------------------------------
def _commercial(pid: str, source: str, ptype: str = "industrial") -> CommercialProperty:
    return CommercialProperty(
        property_id=pid,
        price=2_000_000,
        listing_url=f"https://example.com/{pid}",
        square_feet=40_000,
        price_per_sf=50.0,
        property_type=ptype,
        source=source,
    )


def _market_stats(area: str, ptype: str) -> MarketStats:
    return MarketStats(
        area=area,
        property_type=ptype,
        vacancy_rate=0.08,
        absorption_rate=50_000.0,
        rent_growth_1yr=0.045,
        rent_growth_3yr=0.038,
        rent_growth_5yr=0.042,
        asking_rent_avg=8.5,
        available_space=2_500_000.0,
    )


@pytest.fixture
def stub_services(monkeypatch):
    """Install a fake, ready service container with mocked scrapers."""
    fake = MagicMock()
    fake._ready = True

    fake.crexi = MagicMock()
    fake.crexi.search_industrial = AsyncMock(
        return_value=[_commercial("cx-1", "crexi")]
    )
    fake.crexi.search_office = AsyncMock(
        return_value=[_commercial("cx-2", "crexi", "office")]
    )
    fake.crexi.search_retail = AsyncMock(
        return_value=[_commercial("cx-3", "crexi", "retail")]
    )
    fake.crexi.search_land = AsyncMock(return_value=[])
    fake.crexi.get_property_details = AsyncMock(
        return_value=CommercialPropertyDetail(
            property_id="cx-1",
            price=2_000_000,
            listing_url="https://www.crexi.com/properties/cx-1",
            property_type="industrial",
            source="crexi",
            loading_docks=12,
        )
    )

    fake.loopnet = MagicMock()
    fake.loopnet.search_commercial = AsyncMock(
        return_value=[_commercial("ln-1", "loopnet")]
    )
    fake.loopnet.get_property_details = AsyncMock(
        return_value=CommercialPropertyDetail(
            property_id="ln-1",
            price=3_000_000,
            listing_url="https://www.loopnet.com/Listing/ln-1",
            property_type="industrial",
            source="loopnet",
            loading_docks=20,
        )
    )

    fake.costar = MagicMock()
    fake.costar.get_market_stats = AsyncMock(
        return_value=_market_stats("Dallas", "industrial")
    )

    fake.fetcher = MagicMock()
    fake.fetcher.search_landcom = AsyncMock(return_value=[])

    # Make _svc() return our fake, and neutralize land-property storage.
    monkeypatch.setattr(srv, "_services", fake)

    async def _fake_svc():
        return fake

    monkeypatch.setattr(srv, "_svc", _fake_svc)
    monkeypatch.setattr(srv, "_store_properties", AsyncMock())
    return fake


# -- search_cre ------------------------------------------------------------
@pytest.mark.asyncio
async def test_search_cre_merges_sources(stub_services):
    out = await srv.search_cre("Dallas", "industrial", 10_000, 100_000, 5_000_000)
    assert out.total_count == 2
    assert set(out.sources) == {"crexi", "loopnet"}
    ids = {p.property_id for p in out.properties}
    assert ids == {"cx-1", "ln-1"}
    # crexi industrial path was used (not office)
    stub_services.crexi.search_industrial.assert_awaited_once()
    stub_services.loopnet.search_commercial.assert_awaited_once()


@pytest.mark.asyncio
async def test_search_cre_office_uses_office_method(stub_services):
    out = await srv.search_cre("Austin", "office", 5_000, 50_000, 3_000_000)
    stub_services.crexi.search_office.assert_awaited_once()
    assert any(p.property_type == "office" for p in out.properties)


@pytest.mark.asyncio
async def test_search_cre_retail_uses_retail_method(stub_services):
    # Retail must hit Crexi's dedicated retail search, NOT fall back to office.
    out = await srv.search_cre("Dallas", "retail", 2_000, 20_000, 1_500_000)
    stub_services.crexi.search_retail.assert_awaited_once()
    stub_services.crexi.search_office.assert_not_awaited()
    assert any(p.property_type == "retail" for p in out.properties)


@pytest.mark.asyncio
async def test_search_cre_invalid_type_raises(stub_services):
    with pytest.raises(ToolError):
        await srv.search_cre("Dallas", "castle", 1, 2, 3)


@pytest.mark.asyncio
async def test_search_cre_tolerates_one_source_failure(stub_services):
    stub_services.loopnet.search_commercial = AsyncMock(
        side_effect=RuntimeError("loopnet down")
    )
    out = await srv.search_cre("Dallas", "industrial", 10_000, 100_000, 5_000_000)
    assert out.sources == ["crexi"]
    assert out.total_count == 1


@pytest.mark.asyncio
async def test_search_cre_all_sources_fail_raises(stub_services):
    stub_services.crexi.search_industrial = AsyncMock(
        side_effect=RuntimeError("crexi down")
    )
    stub_services.loopnet.search_commercial = AsyncMock(
        side_effect=RuntimeError("loopnet down")
    )
    with pytest.raises(ToolError):
        await srv.search_cre("Dallas", "industrial", 10_000, 100_000, 5_000_000)


# -- get_market_data -------------------------------------------------------
@pytest.mark.asyncio
async def test_get_market_data_promotes_metrics(stub_services):
    out = await srv.get_market_data("Dallas", "industrial")
    assert isinstance(out.market_stats, MarketStats)
    assert out.vacancy_rate == 0.08
    assert out.absorption_rate == 50_000.0
    assert out.rent_growth_1yr == 0.045
    assert out.rent_growth_3yr == 0.038
    assert out.rent_growth_5yr == 0.042
    assert out.asking_rent_avg == 8.5
    assert out.available_space_sf == 2_500_000.0
    stub_services.costar.get_market_stats.assert_awaited_once_with(
        "Dallas", "industrial"
    )


# -- get_cre_property_details ---------------------------------------------
@pytest.mark.asyncio
async def test_get_cre_details_crexi(stub_services):
    out = await srv.get_cre_property_details("cx-1", "crexi")
    assert out.property.property_id == "cx-1"
    assert out.property.loading_docks == 12
    # bare id should be expanded into a crexi URL
    called_url = stub_services.crexi.get_property_details.await_args.args[0]
    assert called_url.startswith("https://www.crexi.com/properties/")


@pytest.mark.asyncio
async def test_get_cre_details_loopnet(stub_services):
    out = await srv.get_cre_property_details("ln-1", "loopnet")
    assert out.property.property_id == "ln-1"
    assert out.property.loading_docks == 20


@pytest.mark.asyncio
async def test_get_cre_details_passes_full_url(stub_services):
    url = "https://www.crexi.com/properties/cx-1/big-warehouse"
    await srv.get_cre_property_details(url, "crexi")
    called_url = stub_services.crexi.get_property_details.await_args.args[0]
    assert called_url == url


@pytest.mark.asyncio
async def test_get_cre_details_bad_source_raises(stub_services):
    with pytest.raises(ToolError):
        await srv.get_cre_property_details("x", "zillow")


# -- search_all_real_estate -----------------------------------------------
@pytest.mark.asyncio
async def test_search_all_combines_land_and_commercial(stub_services):
    out = await srv.search_all_real_estate("Dallas", 10_000, 100_000, 5_000_000)
    assert "landcom" in out.sources
    assert "crexi" in out.sources
    assert "loopnet" in out.sources
    # crexi: 1 industrial + 1 office; loopnet: 1 industrial + 1 office (same mock)
    # land: empty list (mock). total = commercial only.
    assert out.total_count == len(out.commercial_properties)
    assert out.land_properties == []


@pytest.mark.asyncio
async def test_search_all_tolerates_landcom_failure(stub_services):
    stub_services.fetcher.search_landcom = AsyncMock(
        side_effect=RuntimeError("landcom down")
    )
    out = await srv.search_all_real_estate("Dallas", 10_000, 100_000, 5_000_000)
    assert "landcom" not in out.sources
    assert "crexi" in out.sources and "loopnet" in out.sources


@pytest.mark.asyncio
async def test_search_all_every_source_fails_raises(stub_services):
    stub_services.fetcher.search_landcom = AsyncMock(
        side_effect=RuntimeError("down")
    )
    stub_services.crexi.search_industrial = AsyncMock(
        side_effect=RuntimeError("down")
    )
    stub_services.crexi.search_office = AsyncMock(side_effect=RuntimeError("down"))
    stub_services.loopnet.search_commercial = AsyncMock(
        side_effect=RuntimeError("down")
    )
    with pytest.raises(ToolError):
        await srv.search_all_real_estate("Dallas", 10_000, 100_000, 5_000_000)