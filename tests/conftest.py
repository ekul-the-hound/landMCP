"""Shared pytest fixtures: temp database, sample data, and fake services."""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from typing import List, Optional, Tuple

import pytest

from database.db import DatabaseSession
from database.models import PropertyModel
from database.repositories import PropertyRepository
from models.property import Property


# -- sample factories ------------------------------------------------------
def make_property(
    pid: str = "p1",
    price_per_acre: float = 5000.0,
    acres: float = 10.0,
    area: str = "Smith County",
    city: str = "Tyler",
    state: str = "TX",
    property_type: str = "residential_land",
    lat: float = 32.40,
    lon: float = -95.35,
) -> Property:
    """Build a valid Property with sensible defaults."""
    return Property(
        property_id=pid,
        price=price_per_acre * acres,
        acres=acres,
        price_per_acre=price_per_acre,
        lat=lat,
        lon=lon,
        address="123 County Rd",
        city=city,
        state=state,
        zip_code="75701",
        listing_url=f"https://www.land.com/property/{pid}/",
        broker_name="Jane Broker",
        broker_phone="555-0100",
        amenities=["pond"],
        images=["https://img/1.jpg"],
        property_type=property_type,
        found_date=datetime.now(timezone.utc),
        area_name=area,
    )


def make_row(
    pid: str = "p1",
    price_per_acre: float = 5000.0,
    acres: float = 10.0,
    area: str = "Smith County",
    city: str = "Tyler",
    property_type: str = "residential_land",
    lat: float = 32.40,
    lon: float = -95.35,
) -> PropertyModel:
    """Build a PropertyModel ORM row."""
    return PropertyModel(
        property_id=pid,
        price=price_per_acre * acres,
        acres=acres,
        price_per_acre=price_per_acre,
        lat=lat,
        lon=lon,
        address="123 County Rd",
        city=city,
        state="TX",
        zip_code="75701",
        listing_url=f"https://www.land.com/property/{pid}/",
        broker_name="Jane Broker",
        broker_phone="555-0100",
        amenities=json.dumps(["pond"]),
        images=json.dumps([]),
        property_type=property_type,
        found_date=datetime.now(timezone.utc),
        area_name=area,
    )


@pytest.fixture
def sample_property() -> Property:
    return make_property()


@pytest.fixture
def property_factory():
    """Expose the factory to tests that need custom properties."""
    return make_property


@pytest.fixture
def row_factory():
    return make_row


# -- temp database ---------------------------------------------------------
@pytest.fixture
async def empty_db():
    """A fresh, empty database with tables created."""
    tmp = tempfile.mkdtemp()
    db = DatabaseSession(db_path=os.path.join(tmp, "test.db"))
    await db.create_all()
    yield db
    await db.close()


@pytest.fixture
async def seeded_db(empty_db):
    """Database pre-loaded with a spread of Smith County properties.

    residential ppas: 5000, 6000, 7000, 2000 (avg 5000); plus a farm and a
    Dallas-area listing for filtering tests.
    """
    rows = [
        make_row("p1", 5000),
        make_row("p2", 6000),
        make_row("p3", 7000),
        make_row("p4", 2000),  # underpriced
        make_row("p5", 4000, property_type="farm"),
        make_row("p6", 9000, area="Dallas County", city="Dallas",
                 lat=32.78, lon=-96.80),
    ]
    async with empty_db.session() as session:
        repo = PropertyRepository(session)
        for r in rows:
            await repo.add(r)
    return empty_db


# -- fake location service -------------------------------------------------
class FakeLocationService:
    """Deterministic stand-in for LocationService (no network)."""

    def __init__(
        self,
        center: Optional[Tuple[float, float]] = (32.35, -95.30),
        drive_minutes: Optional[float] = None,
    ) -> None:
        self._center = center
        self._drive = drive_minutes
        self.calls: List[str] = []

    async def geocode_city(self, city: str, state: str = ""):
        self.calls.append(f"geocode_city:{city}")
        return self._center

    async def drive_time_minutes(self, origin, dest):
        self.calls.append("drive_time")
        return self._drive

    async def filter_by_outskirts(self, properties, city, max_drive_time_min=30):
        self.calls.append(f"filter_by_outskirts:{city}")
        # Simple stub: keep everything when a center is set.
        return list(properties) if self._center else []


@pytest.fixture
def fake_location():
    return FakeLocationService()


@pytest.fixture
def fake_location_factory():
    return FakeLocationService
