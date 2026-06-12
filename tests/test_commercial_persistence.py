"""Tests for commercial-listing persistence.

Covers the CommercialPropertyRepository directly (upsert / query / dedup-by-key)
and the server-level round trip: search_cre stores results, get_cre_candidates
reads them back without re-hitting the scrapers.
"""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

import servers.mcp_server as srv
from database.models import CommercialPropertyModel
from database.repositories import CommercialPropertyRepository
from models.commercial import CommercialProperty


# -- helpers ---------------------------------------------------------------
def _row(source: str, pid: str, price: float = 2_000_000, ptype: str = "industrial"):
    return CommercialPropertyModel(
        row_key=CommercialPropertyRepository.row_key(source, pid),
        property_id=pid,
        source=source,
        price=price,
        listing_url=f"https://example.com/{source}/{pid}",
        square_feet=40_000,
        price_per_sf=price / 40_000,
        property_type=ptype,
        area_name="Dallas",
        found_date=datetime.now(timezone.utc),
        images="[]",
    )


def _commercial(pid, source, ptype="industrial"):
    return CommercialProperty(
        property_id=pid,
        price=2_000_000,
        listing_url=f"https://example.com/{pid}",
        square_feet=40_000,
        price_per_sf=50.0,
        property_type=ptype,
        source=source,
    )


# -- repository ------------------------------------------------------------
@pytest.mark.asyncio
async def test_commercial_upsert_and_get(empty_db):
    async with empty_db.session() as s:
        repo = CommercialPropertyRepository(s)
        await repo.upsert(_row("crexi", "cx-1"))
    async with empty_db.session() as s:
        repo = CommercialPropertyRepository(s)
        got = await repo.get_by_row_key("crexi:cx-1")
        assert got is not None
        assert got.property_id == "cx-1"
        assert got.source == "crexi"


@pytest.mark.asyncio
async def test_commercial_no_cross_source_dedup(empty_db):
    # Same listing id from two sources => two distinct rows kept.
    async with empty_db.session() as s:
        repo = CommercialPropertyRepository(s)
        await repo.upsert(_row("crexi", "shared-1", price=2_000_000))
        await repo.upsert(_row("loopnet", "shared-1", price=2_100_000))
    async with empty_db.session() as s:
        repo = CommercialPropertyRepository(s)
        allp = await repo.get_all()
        assert len(allp) == 2
        prices = {r.source: r.price for r in allp}
        assert prices == {"crexi": 2_000_000, "loopnet": 2_100_000}


@pytest.mark.asyncio
async def test_commercial_upsert_updates_existing(empty_db):
    async with empty_db.session() as s:
        repo = CommercialPropertyRepository(s)
        await repo.upsert(_row("crexi", "cx-9", price=1_000_000))
    async with empty_db.session() as s:
        repo = CommercialPropertyRepository(s)
        await repo.upsert(_row("crexi", "cx-9", price=1_250_000))  # price changed
    async with empty_db.session() as s:
        repo = CommercialPropertyRepository(s)
        allp = await repo.get_all()
        assert len(allp) == 1  # updated in place, not duplicated
        assert allp[0].price == 1_250_000


@pytest.mark.asyncio
async def test_commercial_filter_by_area_and_source(empty_db):
    async with empty_db.session() as s:
        repo = CommercialPropertyRepository(s)
        await repo.upsert(_row("crexi", "a", ptype="office"))
        r2 = _row("loopnet", "b")
        r2.area_name = "Austin"
        await repo.upsert(r2)
    async with empty_db.session() as s:
        repo = CommercialPropertyRepository(s)
        assert len(await repo.get_by_area("Dallas")) == 1
        assert len(await repo.get_by_source("loopnet")) == 1


# -- server round trip -----------------------------------------------------
@pytest.fixture
def real_db_services(empty_db, monkeypatch):
    """Service container with a real temp DB but mocked scrapers."""
    fake = MagicMock()
    fake._ready = True
    fake.db = empty_db
    fake.crexi = MagicMock()
    fake.crexi.search_industrial = AsyncMock(
        return_value=[_commercial("cx-1", "crexi")]
    )
    fake.loopnet = MagicMock()
    fake.loopnet.search_commercial = AsyncMock(
        return_value=[_commercial("ln-1", "loopnet")]
    )

    async def _fake_svc():
        return fake

    monkeypatch.setattr(srv, "_services", fake)
    monkeypatch.setattr(srv, "_svc", _fake_svc)
    return fake


@pytest.mark.asyncio
async def test_search_cre_persists_and_candidates_reads_back(real_db_services):
    # search_cre should store both results...
    out = await srv.search_cre("Dallas", "industrial", 10_000, 100_000, 5_000_000)
    assert out.total_count == 2

    # ...and get_cre_candidates should read them back without calling scrapers.
    cand = await srv.get_cre_candidates(area="Dallas")
    assert cand.total_count == 2
    ids = {p.property_id for p in cand.properties}
    assert ids == {"cx-1", "ln-1"}


@pytest.mark.asyncio
async def test_get_cre_candidates_filter_by_source(real_db_services):
    await srv.search_cre("Dallas", "industrial", 10_000, 100_000, 5_000_000)
    cand = await srv.get_cre_candidates(source="crexi")
    assert cand.total_count == 1
    assert cand.properties[0].source == "crexi"
