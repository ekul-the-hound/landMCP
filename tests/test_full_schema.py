"""Tests for the extended full-property schema: normalization, persistence,
and DB migration. Complements the existing fetcher/server tests."""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile

import pytest

import servers.mcp_server as srv
from database.db import DatabaseSession
from database.repositories import PropertyRepository
from models.property import (
    Attachment,
    Phones,
    PriceHistoryEntry,
    Property,
    PropertyDetails,
    PropertyFull,
)
from services.landcom_fetcher import LandcomFetcher


# A trimmed but representative slice of the real Land.com JSON.
SAMPLE_FULL = {
    "id": 20600411,
    "title": "Ultimate Outdoor Hideaway",
    "url": "https://www.land.com/property/x/20600411/",
    "price": 4100000,
    "priceDisplay": "$4,100,000",
    "shortPrice": "$4.1M",
    "pricePerAcre": 14385.96,
    "priceChangeAmount": -150000,
    "priceChangePercentage": -0.0353,
    "acres": 285.0,
    "acresDisplay": "285 acres",
    "beds": 2, "baths": 2, "halfBaths": 1, "homeSqft": 2144,
    "propertyTypes": "Ranches, Recreational Property",
    "propertyTypeBitmask": 134, "status": "Active", "hasHouse": True,
    "listingLevel": 30, "address": "1980 Lake Buffum Road", "city": "Fort Meade",
    "county": "Polk County", "state": "Florida", "stateAbbreviation": "FL",
    "zip": "33841", "latitude": 27.788015, "longitude": -81.633225,
    "lake": "Lake Buffum", "regionName": "Central Florida",
    "lafPropertyId": 34635779, "lwPropertyId": 420005899,
    "brokerName": "Reed Fischbach", "brokerCompany": "Fischbach Land Company",
    "brokerPhone": "(863) 344-3391", "brokerEmail": None,
    "accountId": 42061, "sellerId": 42061, "hasVideo": True,
    "description": "A lovely place", "parcelId": "0|375|abc|1",
    "geocodeAccuracy": 9, "isDiamond": False, "isIrrigated": False,
    "phones": {"office": "(813) 540-1000", "preferred": "(863) 344-3391",
               "cell": None, "fax": None, "tollFree": None, "listing": None},
    "images": ["https://assets.land.com/img/1/xl"], "imageCount": 39,
    "highlights": [], "amenities": ["Boating", "Camping"],
    "priceHistory": [
        {"date": "2025-03-12T00:00:00", "price": 4100000.0, "priceDelta": -3.53},
        {"date": "2024-06-11T00:00:00", "price": 4250000.0, "priceDelta": None},
    ],
    "media": {"youtube": "https://youtu.be/abc", "virtualTourLink": ""},
    "socialMedia": {"facebook": "https://fb.com/x"},
    "attachments": [{"caption": "Aerial.pdf", "url": "https://land.com/x.pdf",
                     "filename": "Aerial.pdf"}],
    "landStarAwards": [{"quarter": 0, "year": 2023}],
}


# -- normalization ---------------------------------------------------------
def test_normalize_full_maps_core_and_extended():
    f = LandcomFetcher(apify_api_key="x")
    full = f.normalize_full_property(SAMPLE_FULL, source="test")
    assert isinstance(full, PropertyFull)
    # backward-compat core
    assert full.property_id == "20600411"  # from 'id'
    assert full.price_per_acre == 14385.96  # from pricePerAcre
    assert full.lat == 27.788015 and full.lon == -81.633225
    # extended scalars
    assert full.title == "Ultimate Outdoor Hideaway"
    assert full.county == "Polk County"
    assert full.state_abbreviation == "FL"
    assert full.beds == 2 and full.baths == 2 and full.half_baths == 1
    assert full.parcel_id == "0|375|abc|1"


def test_normalize_full_preserves_negative_price_change():
    f = LandcomFetcher(apify_api_key="x")
    full = f.normalize_full_property(SAMPLE_FULL, source="test")
    assert full.price_change_amount == -150000.0
    assert full.price_change_percentage == -0.0353


def test_normalize_full_nested_objects():
    f = LandcomFetcher(apify_api_key="x")
    full = f.normalize_full_property(SAMPLE_FULL, source="test")
    assert full.phones.preferred == "(863) 344-3391"
    assert full.media.youtube == "https://youtu.be/abc"
    assert full.social_media.facebook == "https://fb.com/x"
    assert len(full.price_history) == 2
    assert full.price_history[0].price_delta == -3.53
    assert full.price_history[1].price_delta is None  # null preserved
    assert len(full.attachments) == 1
    assert full.attachments[0].filename == "Aerial.pdf"
    assert full.land_star_awards[0].year == 2023


def test_normalize_full_sparse_payload_no_error():
    f = LandcomFetcher(apify_api_key="x")
    sparse = {"id": "p99", "price": 50000, "acres": 10}
    full = f.normalize_full_property(sparse, source="sparse")
    assert full.property_id == "p99"
    assert full.title is None and full.county is None
    assert full.phones.office is None
    assert full.price_history == []
    assert full.attachments == []


def test_normalize_lite_still_works_and_has_cheap_extras():
    f = LandcomFetcher(apify_api_key="x")
    lite = f.normalize_raw_property(SAMPLE_FULL, source="test")
    assert isinstance(lite, Property)
    assert lite.property_id == "20600411"
    assert lite.title == "Ultimate Outdoor Hideaway"  # cheap extra present
    assert lite.status == "Active"
    # lite tier does not carry the heavy nested objects
    assert not hasattr(lite, "phones")


def test_normalize_missing_acreage_still_raises():
    from services.landcom_fetcher import PropertyValidationError
    f = LandcomFetcher(apify_api_key="x")
    with pytest.raises(PropertyValidationError):
        f.normalize_full_property({"id": "x", "price": 1000, "acres": 0}, "t")


def test_build_property_details_full():
    f = LandcomFetcher(apify_api_key="x")
    details = f.build_property_details(SAMPLE_FULL, source="test")
    assert isinstance(details, PropertyDetails)
    assert details.description == "A lovely place"
    assert details.parcel_id == "0|375|abc|1"
    assert details.phones.office == "(813) 540-1000"
    assert len(details.price_history) == 2


# -- persistence round-trip ------------------------------------------------
@pytest.mark.asyncio
async def test_full_property_round_trips_through_db():
    tmp = tempfile.mkdtemp()
    db = DatabaseSession(db_path=os.path.join(tmp, "rt.db"))
    await db.create_all()

    f = LandcomFetcher(apify_api_key="x")
    full = f.normalize_full_property(SAMPLE_FULL, source="test")

    row = srv._property_to_row(full)
    async with db.session() as s:
        await PropertyRepository(s).add(row)
    async with db.session() as s:
        got = await PropertyRepository(s).get_by_id("20600411")

    assert got.title == "Ultimate Outdoor Hideaway"
    assert got.price_change_amount == -150000.0
    assert got.phones_office == "(813) 540-1000"
    assert got.parcel_id == "0|375|abc|1"
    # nested JSON persisted
    ph = json.loads(got.price_history_json)
    assert ph[0]["price_delta"] == -3.53
    # read back as lite Property
    lite = srv._row_to_property(got)
    assert lite.beds == 2 and lite.county == "Polk County"
    await db.close()


# -- migration -------------------------------------------------------------
@pytest.mark.asyncio
async def test_migration_adds_columns_without_dropping_data():
    tmp = tempfile.mkdtemp()
    dbpath = os.path.join(tmp, "old.db")

    # Hand-build an old-schema table with one row.
    conn = sqlite3.connect(dbpath)
    conn.execute(
        """CREATE TABLE properties (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            property_id TEXT UNIQUE NOT NULL,
            price REAL NOT NULL, acres REAL NOT NULL, price_per_acre REAL NOT NULL,
            lat REAL NOT NULL, lon REAL NOT NULL, found_date TIMESTAMP)"""
    )
    conn.execute(
        "INSERT INTO properties (property_id, price, acres, price_per_acre, lat, lon, found_date)"
        " VALUES ('OLD1', 100000, 20, 5000, 32.0, -95.0, '2025-01-01')"
    )
    conn.commit()
    old_cols = {r[1] for r in conn.execute("PRAGMA table_info(properties)").fetchall()}
    conn.close()

    db = DatabaseSession(db_path=dbpath)
    await db.create_all()  # triggers migration
    await db.close()

    conn = sqlite3.connect(dbpath)
    new_cols = {r[1] for r in conn.execute("PRAGMA table_info(properties)").fetchall()}
    row = conn.execute(
        "SELECT property_id, price FROM properties WHERE property_id='OLD1'"
    ).fetchone()
    conn.close()

    assert len(new_cols) > len(old_cols)
    assert {"parcel_id", "phones_office", "price_history_json"} <= new_cols
    assert row == ("OLD1", 100000.0)  # data preserved


@pytest.mark.asyncio
async def test_migration_idempotent():
    tmp = tempfile.mkdtemp()
    db = DatabaseSession(db_path=os.path.join(tmp, "idem.db"))
    await db.create_all()
    # Running again should be a no-op (no error).
    await db.migrate_properties_table()
    await db.close()
