"""Tests for LocationService."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from models.property import Property
from services.location_service import (
    GeocodeError,
    LocationService,
    haversine_miles,
)
from tests.conftest import make_property


def _fake_session(json_payload, status=200):
    """Build a mock aiohttp.ClientSession context manager."""
    resp = MagicMock()
    resp.status = status
    resp.json = AsyncMock(return_value=json_payload)
    get_cm = MagicMock()
    get_cm.__aenter__ = AsyncMock(return_value=resp)
    get_cm.__aexit__ = AsyncMock(return_value=False)
    session = MagicMock()
    session.get = MagicMock(return_value=get_cm)
    session_cm = MagicMock()
    session_cm.__aenter__ = AsyncMock(return_value=session)
    session_cm.__aexit__ = AsyncMock(return_value=False)
    return session_cm


# -- haversine / distance --------------------------------------------------
def test_haversine_tyler_to_dallas():
    d = haversine_miles(32.35, -95.30, 32.78, -96.80)
    assert 80 < d < 100


def test_haversine_zero_distance():
    assert haversine_miles(32.0, -95.0, 32.0, -95.0) == 0.0


def test_compute_distance_method():
    ls = LocationService()
    d = ls.compute_distance(32.35, -95.30, 32.40, -95.35)
    assert 0 < d < 10


# -- fallbacks -------------------------------------------------------------
def test_drive_time_fallback():
    ls = LocationService()
    assert ls.drive_time_fallback(45) == 60.0  # 45mi @ 45mph = 1h
    assert ls.drive_time_fallback(0) == 0.0
    assert ls.drive_time_fallback(-5) == 0.0


def test_is_within_radius():
    ls = LocationService()
    assert ls.is_within_radius(32.40, -95.35, 32.35, -95.30, 25) is True
    assert ls.is_within_radius(32.78, -96.80, 32.35, -95.30, 25) is False


def test_get_radius_rural_vs_urban():
    ls = LocationService()
    rural = ls.get_radius_for_drive_time("Tyler", 30)
    urban = ls.get_radius_for_drive_time("Dallas", 30)
    assert rural == 22.5
    assert urban < rural


# -- geocoding (mocked) ----------------------------------------------------
@pytest.mark.asyncio
async def test_geocode_city_mocked():
    ls = LocationService()
    with patch("aiohttp.ClientSession",
               return_value=_fake_session([{"lat": "32.35", "lon": "-95.30"}])):
        coords = await ls.geocode_city("Tyler", "TX")
    assert coords == (32.35, -95.30)


@pytest.mark.asyncio
async def test_geocode_city_caches():
    ls = LocationService()
    with patch("aiohttp.ClientSession",
               return_value=_fake_session([{"lat": "1", "lon": "2"}])) as m:
        await ls.geocode_city("Tyler", "TX")
        await ls.geocode_city("Tyler", "TX")  # cached -> no second call
    assert m.call_count == 1


@pytest.mark.asyncio
async def test_geocode_city_not_found_raises():
    ls = LocationService()
    with patch("aiohttp.ClientSession", return_value=_fake_session([])):
        with pytest.raises(GeocodeError):
            await ls.geocode_city("Nowhereville", "ZZ")


@pytest.mark.asyncio
async def test_geocode_address_with_fallback_to_city():
    ls = LocationService()
    # First call (address) returns empty, fallback city returns coords.
    payloads = [[], [{"lat": "32.35", "lon": "-95.30"}]]

    def _side_effect(*a, **k):
        return _fake_session(payloads.pop(0))

    with patch("aiohttp.ClientSession", side_effect=_side_effect):
        coords = await ls.geocode("Bad Addr", "Tyler", "TX")
    assert coords == (32.35, -95.30)


@pytest.mark.asyncio
async def test_geocode_total_failure_raises():
    ls = LocationService()
    with patch("aiohttp.ClientSession", return_value=_fake_session([])):
        with pytest.raises(GeocodeError):
            await ls.geocode("Bad", "AlsoBad", "ZZ")


# -- drive time (mocked OSRM) ---------------------------------------------
@pytest.mark.asyncio
async def test_compute_drive_time_mocked():
    ls = LocationService()
    with patch("aiohttp.ClientSession",
               return_value=_fake_session({"routes": [{"duration": 1800.0}]})):
        mins = await ls.compute_drive_time(32.35, -95.30, 32.40, -95.35)
    assert mins == 30.0


@pytest.mark.asyncio
async def test_compute_drive_time_http_error_returns_none():
    ls = LocationService()
    with patch("aiohttp.ClientSession", return_value=_fake_session({}, status=500)):
        mins = await ls.compute_drive_time(32.35, -95.30, 32.40, -95.35)
    assert mins is None


@pytest.mark.asyncio
async def test_drive_time_minutes_falls_back_to_distance():
    ls = LocationService()
    with patch("aiohttp.ClientSession", return_value=_fake_session({}, status=500)):
        mins = await ls.drive_time_minutes((32.35, -95.30), (32.40, -95.35))
    assert mins is not None and mins > 0


# -- filter_by_outskirts ---------------------------------------------------
@pytest.mark.asyncio
async def test_filter_by_outskirts_keeps_near_drops_far():
    ls = LocationService()
    ls._city_cache["tyler|"] = (32.35, -95.30)  # pre-seed, no geocode network

    near = make_property("near", lat=32.40, lon=-95.35)
    far = make_property("far", lat=33.50, lon=-96.80)

    # Force routing offline so it uses radius fallback.
    with patch("aiohttp.ClientSession", return_value=_fake_session({}, status=500)):
        kept = await ls.filter_by_outskirts([near, far], "Tyler", 30)
    ids = {p.property_id for p in kept}
    assert "near" in ids and "far" not in ids


@pytest.mark.asyncio
async def test_filter_by_outskirts_no_center_returns_empty():
    ls = LocationService()
    with patch("aiohttp.ClientSession", return_value=_fake_session([])):
        kept = await ls.filter_by_outskirts(
            [make_property("x")], "Nowhereville", 30
        )
    assert kept == []
