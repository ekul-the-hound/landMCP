"""Tests for utils: helpers and config."""

from __future__ import annotations

import pytest
from pydantic import ValidationError as PydanticValidationError

from models.property import SearchQuery
from utils.config import Settings, get_settings
from utils.helpers import (
    async_retry,
    format_acres,
    format_currency,
    json_deserialize,
    json_serialize,
    sanitize_query,
)


# -- helpers ---------------------------------------------------------------
def test_format_currency():
    assert format_currency(123456) == "$123,456"
    assert format_currency(0) == "$0"
    assert format_currency(50000.7) == "$50,001"


def test_format_acres():
    assert format_acres(12.5) == "12.5 acres"
    assert format_acres(12.0) == "12 acres"
    assert format_acres(1) == "1 acre"
    assert format_acres(0.25) == "0.25 acres"


def test_sanitize_query():
    assert sanitize_query("Smith County, TX!! @#$") == "Smith County, TX"
    assert sanitize_query("  multiple   spaces  ") == "multiple spaces"
    assert sanitize_query("5-10 acres") == "5-10 acres"


def test_json_serialize_roundtrip():
    q = SearchQuery(area="Tyler", area_type="city", min_acres=5)
    s = json_serialize(q)
    q2 = json_deserialize(s, SearchQuery)
    assert q2.area == "Tyler" and q2.min_acres == 5


def test_json_serialize_rejects_non_model():
    with pytest.raises(TypeError):
        json_serialize({"not": "a model"})


def test_json_deserialize_invalid_raises():
    with pytest.raises(ValueError):
        json_deserialize('{"area": 123}', SearchQuery)


@pytest.mark.asyncio
async def test_async_retry_succeeds_after_failures():
    calls = {"n": 0}

    async def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise RuntimeError("boom")
        return "ok"

    result = await async_retry(flaky, attempts=3, delays=[0.01, 0.01])
    assert result == "ok"
    assert calls["n"] == 3


@pytest.mark.asyncio
async def test_async_retry_exhausts():
    async def always_fail():
        raise RuntimeError("nope")

    with pytest.raises(RuntimeError):
        await async_retry(always_fail, attempts=2, delays=[0.01])


@pytest.mark.asyncio
async def test_async_retry_reuses_last_delay():
    # delays shorter than attempts-1 should not IndexError.
    calls = {"n": 0}

    async def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise RuntimeError("x")
        return "done"

    result = await async_retry(flaky, attempts=3, delays=[0.01])
    assert result == "done"


# -- config ----------------------------------------------------------------
def test_settings_defaults():
    s = Settings(_env_file=None)
    assert s.database_path == "./data/landcom.db"
    assert s.max_concurrent_requests == 10
    assert s.cache_ttl_hours == 1
    assert s.log_level == "INFO"


def test_settings_log_level_normalized():
    s = Settings(_env_file=None, log_level="debug")
    assert s.log_level == "DEBUG"


def test_settings_invalid_log_level():
    with pytest.raises(PydanticValidationError):
        Settings(_env_file=None, log_level="LOUD")


def test_settings_positive_validation():
    with pytest.raises(PydanticValidationError):
        Settings(_env_file=None, max_concurrent_requests=0)
    with pytest.raises(PydanticValidationError):
        Settings(_env_file=None, cache_ttl_hours=0)


def test_settings_properties():
    s = Settings(_env_file=None, cache_ttl_hours=2, apify_api_key="k")
    assert s.cache_ttl_seconds == 7200
    assert s.use_apify is True
    s2 = Settings(_env_file=None)
    assert s2.use_apify is False


def test_get_settings_cached():
    a = get_settings()
    b = get_settings()
    assert a is b
