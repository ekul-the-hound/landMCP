"""Unit tests for PropertyAnalyzer."""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone

import pytest

from database.db import DatabaseSession
from database.models import PropertyModel
from models.property import AreaStats, Property
from services.property_analyzer import (
    PropertyAnalyzer,
    calculate_median,
    calculate_std_dev,
    haversine_miles,
    normalize_score,
)


# -- helper functions ------------------------------------------------------
def test_calculate_median_odd():
    assert calculate_median([3, 1, 2]) == 2.0


def test_calculate_median_even():
    assert calculate_median([1, 2, 3, 4]) == 2.5


def test_calculate_median_empty():
    assert calculate_median([]) == 0.0


def test_calculate_std_dev_single():
    assert calculate_std_dev([5]) == 0.0


def test_calculate_std_dev_known():
    # population stdev of [2,4,4,4,5,5,7,9] = 2.0
    assert abs(calculate_std_dev([2, 4, 4, 4, 5, 5, 7, 9]) - 2.0) < 1e-9


def test_normalize_score_midpoint():
    assert normalize_score(5, 0, 10) == 50.0


def test_normalize_score_clamps():
    assert normalize_score(-5, 0, 10) == 0.0
    assert normalize_score(15, 0, 10) == 100.0


def test_normalize_score_degenerate_range():
    assert normalize_score(5, 5, 5) == 0.0


def test_haversine_known_distance():
    # Tyler, TX -> Dallas, TX ~ 90 miles
    d = haversine_miles((32.35, -95.30), (32.78, -96.80))
    assert 80 < d < 100


# -- scoring (no DB) -------------------------------------------------------
def _prop(ppa: float, acres: float = 10.0, ptype="residential_land",
          lat=32.0, lon=-95.0, pid="x") -> Property:
    return Property(
        property_id=pid, price=ppa * acres, acres=acres, price_per_acre=ppa,
        lat=lat, lon=lon, address="", city="", state="", zip_code="",
        listing_url="", broker_name="", broker_phone="", property_type=ptype,
        found_date=datetime.now(timezone.utc),
    )


def _stats(avg: float) -> AreaStats:
    return AreaStats(
        area_name="a", avg_price_per_acre=avg, median_price_per_acre=avg,
        min_price_per_acre=0, max_price_per_acre=0, total_listings=1,
        std_dev_price_per_acre=0, date_computed=datetime.now(timezone.utc),
        sample_size=1,
    )


@pytest.mark.parametrize("ppa,avg,expected", [
    (5000, 10000, 100.0),   # discount -0.50
    (11000, 10000, 0.0),    # discount +0.10
    (8000, 10000, 50.0),    # discount -0.20
    (2000, 10000, 100.0),   # discount -0.80, clamped
])
def test_score_underpricing_boundaries(ppa, avg, expected):
    an = PropertyAnalyzer.__new__(PropertyAnalyzer)
    up = an.score_underpricing(_prop(ppa), _stats(avg))
    assert abs(up.underprice_score - expected) < 0.02


def test_score_underpricing_zero_avg_is_neutral():
    an = PropertyAnalyzer.__new__(PropertyAnalyzer)
    up = an.score_underpricing(_prop(5000), _stats(0))
    assert up.discount_percentage == 0.0


def test_score_underpricing_sets_fields():
    an = PropertyAnalyzer.__new__(PropertyAnalyzer)
    up = an.score_underpricing(_prop(8000), _stats(10000))
    assert up.area_avg_price_per_acre == 10000
    assert up.discount_percentage == -0.20
    assert up.is_outskirts is False


# -- DB-backed tests -------------------------------------------------------
def _row(pid, ppa, acres=10.0, area="Smith County", ptype="residential_land",
         lat=32.35, lon=-95.30, city="Tyler"):
    return PropertyModel(
        property_id=pid, price=ppa * acres, acres=acres, price_per_acre=ppa,
        lat=lat, lon=lon, address="", city=city, state="TX", zip_code="",
        listing_url="", broker_name="", broker_phone="",
        amenities="[]", images="[]", property_type=ptype,
        found_date=datetime.now(timezone.utc), area_name=area,
    )


@pytest.fixture
async def db_with_data():
    tmp = tempfile.mkdtemp()
    db = DatabaseSession(db_path=os.path.join(tmp, "an.db"))
    await db.create_all()
    async with db.session() as s:
        s.add_all([
            _row("p1", 5000), _row("p2", 6000), _row("p3", 7000),
            _row("p4", 2000),  # underpriced
            _row("p5", 4000, ptype="farm"),  # different type
        ])
    yield db
    await db.close()


@pytest.mark.asyncio
async def test_compute_area_stats(db_with_data):
    an = PropertyAnalyzer(db=db_with_data)
    stats = await an.compute_area_stats("Smith County", "residential_land")
    # residential ppas: 5000,6000,7000,2000 -> avg 5000, median 5500
    assert stats.sample_size == 4
    assert stats.avg_price_per_acre == 5000.0
    assert stats.median_price_per_acre == 5500.0
    assert stats.min_price_per_acre == 2000.0
    assert stats.max_price_per_acre == 7000.0


@pytest.mark.asyncio
async def test_compute_area_stats_empty():
    tmp = tempfile.mkdtemp()
    db = DatabaseSession(db_path=os.path.join(tmp, "empty.db"))
    await db.create_all()
    an = PropertyAnalyzer(db=db)
    stats = await an.compute_area_stats("Nowhere")
    assert stats.sample_size == 0
    assert stats.avg_price_per_acre == 0.0
    await db.close()


@pytest.mark.asyncio
async def test_compute_area_stats_cached(db_with_data):
    an = PropertyAnalyzer(db=db_with_data)
    s1 = await an.compute_area_stats("Smith County")
    # mutate cache sentinel indirectly: second call should hit cache (same object)
    s2 = await an.compute_area_stats("Smith County")
    assert s1 is s2


@pytest.mark.asyncio
async def test_find_underpriced(db_with_data):
    an = PropertyAnalyzer(db=db_with_data)
    # avg 5000; threshold 0.20 -> cutoff discount <= -0.20 -> ppa <= 4000
    # only p4 (2000) qualifies among residential
    results = await an.find_underpriced("Smith County", 1, 100, 0.20)
    assert [p.property_id for p in results] == ["p4"]
    assert results[0].underprice_score > 50


@pytest.mark.asyncio
async def test_find_underpriced_sorted_desc(db_with_data):
    an = PropertyAnalyzer(db=db_with_data)
    results = await an.find_underpriced("Smith County", 1, 100, 0.0)
    scores = [p.underprice_score for p in results]
    assert scores == sorted(scores, reverse=True)


@pytest.mark.asyncio
async def test_compute_comparable_price(db_with_data):
    an = PropertyAnalyzer(db=db_with_data)
    target = _prop(9999, acres=10.0, pid="target")
    # comps: residential within 5-15 acres -> p1..p4 (5000,6000,7000,2000)
    median = await an.compute_comparable_price(target, "Smith County")
    assert median == 5500.0  # median of [2000,5000,6000,7000]


# -- outskirts with fake location service ---------------------------------
class FakeLocation:
    def __init__(self, center, drive_minutes=None):
        self._center = center
        self._drive = drive_minutes

    async def geocode_city(self, city):
        return self._center

    async def drive_time_minutes(self, origin, dest):
        return self._drive


@pytest.mark.asyncio
async def test_is_outskirts_drive_time():
    an = PropertyAnalyzer(
        db=_DummyDB(),
        location_service=FakeLocation((32.35, -95.30), drive_minutes=20),
    )
    prop = _prop(5000, lat=32.40, lon=-95.40)
    assert await an.is_outskirts_property(prop, "Tyler", 30) is True


@pytest.mark.asyncio
async def test_is_outskirts_radius_fallback():
    # No drive time -> radius fallback. Center Tyler, prop ~5mi away.
    an = PropertyAnalyzer(
        db=_DummyDB(), location_service=FakeLocation((32.35, -95.30), drive_minutes=None)
    )
    near = _prop(5000, lat=32.40, lon=-95.35)
    far = _prop(5000, lat=33.50, lon=-96.80)  # ~100mi
    assert await an.is_outskirts_property(near, "Tyler", 30) is True
    assert await an.is_outskirts_property(far, "Tyler", 30) is False


@pytest.mark.asyncio
async def test_is_outskirts_no_center_returns_false():
    an = PropertyAnalyzer(db=_DummyDB(), location_service=FakeLocation(None))
    assert await an.is_outskirts_property(_prop(5000), "Tyler", 30) is False


@pytest.mark.asyncio
async def test_identify_outskirts_filters():
    an = PropertyAnalyzer(
        db=_DummyDB(), location_service=FakeLocation((32.35, -95.30))
    )
    near = _prop(5000, lat=32.40, lon=-95.35, pid="near")
    far = _prop(5000, lat=33.50, lon=-96.80, pid="far")
    out = await an.identify_outskirts([near, far], "Tyler", 30)
    assert [p.property_id for p in out] == ["near"]


class _DummyDB:
    """Stands in for DatabaseSession when a test never touches the DB."""
    def session(self):
        raise AssertionError("DB should not be accessed in this test")
