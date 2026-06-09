"""Direct tests for the repository data-access layer."""

from __future__ import annotations

import pytest

from database.repositories import (
    PropertyRepository,
    SavedPropertyRepository,
    ScanRepository,
)
from database.models import ScanModel
from datetime import datetime, timezone
from models.property import SearchQuery
from tests.conftest import make_row


@pytest.mark.asyncio
async def test_property_get_all_and_by_id(seeded_db):
    async with seeded_db.session() as s:
        repo = PropertyRepository(s)
        allp = await repo.get_all()
        assert len(allp) == 6
        one = await repo.get_by_id("p3")
        assert one.price_per_acre == 7000


@pytest.mark.asyncio
async def test_property_search_filters(seeded_db):
    async with seeded_db.session() as s:
        repo = PropertyRepository(s)
        q = SearchQuery(area="Smith", min_acres=5, max_acres=20,
                        min_price=40000, max_price=100000,
                        property_types=["residential_land"], area_type="county")
        results = await repo.search(q)
        assert all(r.property_type == "residential_land" for r in results)
        assert all(40000 <= r.price <= 100000 for r in results)


@pytest.mark.asyncio
async def test_property_update_and_delete(seeded_db):
    async with seeded_db.session() as s:
        repo = PropertyRepository(s)
        row = await repo.get_by_id("p1")
        row.price_per_acre = 5555
        await repo.update(row)
    async with seeded_db.session() as s:
        repo = PropertyRepository(s)
        assert (await repo.get_by_id("p1")).price_per_acre == 5555
        assert await repo.delete("p2") is True
        assert await repo.delete("ghost") is False


@pytest.mark.asyncio
async def test_property_get_underpriced(seeded_db):
    async with seeded_db.session() as s:
        repo = PropertyRepository(s)
        # area avg across ALL types in Smith: (5000+6000+7000+2000+4000)/5 = 4800
        # cutoff at 0.20 -> 3840 -> only p4 (2000)
        under = await repo.get_underpriced("Smith", 0.20)
        assert any(r.property_id == "p4" for r in under)


@pytest.mark.asyncio
async def test_property_get_outskirts_returns_area(seeded_db):
    async with seeded_db.session() as s:
        repo = PropertyRepository(s)
        rows = await repo.get_outskirts("Tyler", 30)
        assert len(rows) >= 1


@pytest.mark.asyncio
async def test_saved_property_lifecycle(seeded_db):
    async with seeded_db.session() as s:
        saved = SavedPropertyRepository(s)
        await saved.add("p1", "note one")
        # upsert
        await saved.add("p1", "note two")
        got = await saved.get_by_property_id("p1")
        assert got.notes == "note two"
        # update_notes
        await saved.update_notes("p1", "note three")
        assert (await saved.get_by_property_id("p1")).notes == "note three"
        # get_by_user returns all (single-user)
        assert len(await saved.get_by_user("anyone")) == 1
        # remove
        assert await saved.remove("p1") is True
        assert await saved.get_by_property_id("p1") is None


@pytest.mark.asyncio
async def test_saved_update_notes_missing(seeded_db):
    async with seeded_db.session() as s:
        saved = SavedPropertyRepository(s)
        assert await saved.update_notes("ghost", "x") is None


@pytest.mark.asyncio
async def test_scan_repository(seeded_db):
    async with seeded_db.session() as s:
        scans = ScanRepository(s)
        await scans.add(ScanModel(
            scan_id="sc1", area_name="Smith County", properties_found=5,
            underpriced_count=1, outskirts_count=0,
            timestamp=datetime.now(timezone.utc), duration_seconds=3.0,
            config="{}",
        ))
        assert (await scans.get_by_id("sc1")).properties_found == 5
        assert len(await scans.get_by_area("Smith County")) == 1
        assert len(await scans.get_all()) == 1
