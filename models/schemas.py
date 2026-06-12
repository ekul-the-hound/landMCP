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
from models.commercial import (
    CommercialProperty,
    CommercialPropertyDetail,
    MarketStats,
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


# ==========================================================================
# Commercial real-estate (CRE) tool schemas
#
# These wrap the commercial models (Crexi / LoopNet listings, CoStar market
# stats). Note the CRE listing tools return CommercialProperty, which is a
# distinct model from the land-oriented Property (square_feet / cap_rate / noi
# instead of required acreage). The prompt refers to these loosely as
# "Property"; the concrete type is CommercialProperty.
# ==========================================================================

# --- search_cre ------------------------------------------------------------
class SearchCREInput(_Schema):
    area: str
    property_type: str
    min_sf: float = Field(..., ge=0)
    max_sf: float = Field(..., ge=0)
    max_price: float = Field(..., ge=0)


class SearchCREOutput(_Schema):
    properties: List[CommercialProperty]
    total_count: int = Field(..., ge=0)
    sources: List[str]


# --- get_market_data -------------------------------------------------------
class GetMarketDataInput(_Schema):
    area: str
    property_type: str


class GetMarketDataOutput(_Schema):
    market_stats: MarketStats
    vacancy_rate: Optional[float] = None
    absorption_rate: Optional[float] = None
    rent_growth_1yr: Optional[float] = None
    rent_growth_3yr: Optional[float] = None
    rent_growth_5yr: Optional[float] = None
    asking_rent_avg: Optional[float] = None
    available_space_sf: Optional[float] = None


# --- get_cre_property_details ----------------------------------------------
class GetCREPropertyDetailsInput(_Schema):
    property_id: str
    source: str


class GetCREPropertyDetailsOutput(_Schema):
    property: CommercialPropertyDetail


# --- search_all_real_estate ------------------------------------------------
class SearchAllRealEstateInput(_Schema):
    area: str
    min_sf: float = Field(..., ge=0)
    max_sf: float = Field(..., ge=0)
    max_price: float = Field(..., ge=0)
    min_acres: Optional[float] = Field(default=None, ge=0)
    max_acres: Optional[float] = Field(default=None, ge=0)


class SearchAllRealEstateOutput(_Schema):
    land_properties: List[Property]
    commercial_properties: List[CommercialProperty]
    total_count: int = Field(..., ge=0)
    sources: List[str]


# --- get_cre_candidates ----------------------------------------------------
class GetCRECandidatesInput(_Schema):
    area: Optional[str] = None
    source: Optional[str] = None


class GetCRECandidatesOutput(_Schema):
    properties: List[CommercialProperty]
    total_count: int = Field(..., ge=0)