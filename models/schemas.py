"""MCP tool input/output schemas.

Each MCP tool has a paired Input and Output model. These wrap the core
domain models from ``models.property`` and define the contract exposed
over the MCP interface.
"""

from __future__ import annotations

from typing import List, Optional

from pydantic import BaseModel, ConfigDict, Field

from models.property import (
    AreaStats,
    MapMarker,
    Property,
    PropertyDetails,
    SavedProperty,
    ScanConfig,
    ScanResult,
    SearchQuery,
    UnderpricedProperty,
)


class _Schema(BaseModel):
    """Shared config for tool schemas."""

    model_config = ConfigDict(strict=True, extra="forbid")


# --- search_area -----------------------------------------------------------
class SearchAreaInput(_Schema):
    query: SearchQuery


class SearchAreaOutput(_Schema):
    properties: List[Property]
    total_count: int = Field(..., ge=0)


# --- get_area_stats --------------------------------------------------------
class GetAreaStatsInput(_Schema):
    area: str
    property_type: str = "residential_land"


class GetAreaStatsOutput(_Schema):
    stats: AreaStats


# --- find_underpriced ------------------------------------------------------
class FindUnderpricedInput(_Schema):
    area: str
    min_acres: float = Field(..., gt=0)
    max_acres: float = Field(..., gt=0)
    discount_threshold: float = Field(default=0.20, ge=0, le=1)


class FindUnderpricedOutput(_Schema):
    properties: List[UnderpricedProperty]
    area_stats: AreaStats


# --- filter_outskirts ------------------------------------------------------
class FilterOutskirtsInput(_Schema):
    city: str
    max_drive_time_min: int = Field(default=30, gt=0)
    min_acres: float = Field(default=5, gt=0)


class FilterOutskirtsOutput(_Schema):
    properties: List[Property]


# --- get_property_details --------------------------------------------------
class GetPropertyDetailsInput(_Schema):
    property_id: str


class GetPropertyDetailsOutput(_Schema):
    property: PropertyDetails


# --- run_area_scan ---------------------------------------------------------
class RunAreaScanInput(_Schema):
    area: str
    config: ScanConfig


class RunAreaScanOutput(_Schema):
    result: ScanResult


# --- save_property ---------------------------------------------------------
class SavePropertyInput(_Schema):
    property_id: str
    notes: str = ""


class SavePropertyOutput(_Schema):
    success: bool
    saved_count: int = Field(..., ge=0)


# --- get_saved_properties --------------------------------------------------
class GetSavedPropertiesOutput(_Schema):
    properties: List[SavedProperty]


# --- get_candidates --------------------------------------------------------
class GetCandidatesInput(_Schema):
    area: Optional[str] = None


class GetCandidatesOutput(_Schema):
    properties: List[UnderpricedProperty]


# --- get_map_markers -------------------------------------------------------
class GetMapMarkersInput(_Schema):
    property_ids: List[str]


class GetMapMarkersOutput(_Schema):
    markers: List[MapMarker]
