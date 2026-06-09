"""Pydantic data models for Land.com property data.

All models use Pydantic v2 with strict validation. Datetime fields are
serialized to ISO 8601 strings via a shared serializer.
"""

from __future__ import annotations

from datetime import datetime
from typing import Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field, field_serializer


class _Base(BaseModel):
    """Shared base config for all models.

    - strict: enforce exact types (no silent coercion)
    - validate_assignment: re-validate on attribute assignment
    - datetime fields serialize to ISO 8601
    """

    model_config = ConfigDict(
        strict=True,
        validate_assignment=True,
        extra="forbid",
    )

    @field_serializer("*", when_used="json", check_fields=False)
    def _serialize_datetimes(self, value: object) -> object:
        if isinstance(value, datetime):
            return value.isoformat()
        return value


class Property(_Base):
    """Core property data for a single land listing."""

    property_id: str = Field(..., description="Unique identifier for the property")
    price: float = Field(..., ge=0)
    acres: float = Field(..., gt=0)
    price_per_acre: float = Field(..., ge=0)
    lat: float = Field(..., ge=-90, le=90)
    lon: float = Field(..., ge=-180, le=180)
    address: str
    city: str
    state: str
    zip_code: str
    listing_url: str
    broker_name: str
    broker_phone: str
    amenities: List[str] = Field(default_factory=list)
    images: List[str] = Field(default_factory=list)
    boundary_polygon: Optional[List[Dict[str, float]]] = Field(
        default=None, description="List of {lat, lon} boundary points"
    )
    utilities: Optional[str] = None
    zoning: Optional[str] = None
    year_built: Optional[int] = Field(default=None, ge=0)
    lot_shape: Optional[str] = None
    property_type: str = Field(
        ...,
        description='e.g. "residential_land", "farm", "recreational", "timber"',
    )
    found_date: datetime
    area_name: Optional[str] = None


class PropertyDetails(Property):
    """Extended property details, including history and disclosures."""

    description: str
    tax_history: List[Dict] = Field(default_factory=list)
    price_history: List[Dict] = Field(default_factory=list)
    school_district: Optional[str] = None
    flood_zone: Optional[str] = None
    easements: Optional[List[str]] = None


class AreaStats(_Base):
    """Aggregate price statistics for an area."""

    area_name: str
    avg_price_per_acre: float = Field(..., ge=0)
    median_price_per_acre: float = Field(..., ge=0)
    min_price_per_acre: float = Field(..., ge=0)
    max_price_per_acre: float = Field(..., ge=0)
    total_listings: int = Field(..., ge=0)
    std_dev_price_per_acre: float = Field(..., ge=0)
    date_computed: datetime
    sample_size: int = Field(..., ge=0)


class UnderpricedProperty(Property):
    """A property annotated with underprice scoring relative to its area."""

    underprice_score: float = Field(
        ..., ge=0, le=100, description="0-100; higher = more underpriced"
    )
    discount_percentage: float = Field(
        ..., description="Negative fraction, e.g. -0.25 = 25% below average"
    )
    area_avg_price_per_acre: float = Field(..., ge=0)
    is_outskirts: bool
    drive_time_to_city_min: Optional[float] = Field(default=None, ge=0)


class SearchQuery(_Base):
    """Parameters for a property search."""

    area: str
    min_acres: Optional[float] = Field(default=None, gt=0)
    max_acres: Optional[float] = Field(default=None, gt=0)
    max_price: Optional[float] = Field(default=None, ge=0)
    min_price: Optional[float] = Field(default=None, ge=0)
    property_types: Optional[List[str]] = None
    area_type: str = Field(
        ..., description='"outskirts", "county", "radius", or "city"'
    )
    radius_miles: Optional[float] = Field(
        default=None, gt=0, description="For radius searches"
    )
    max_drive_time_min: Optional[float] = Field(
        default=None, gt=0, description="For outskirts searches"
    )


class ScanConfig(_Base):
    """Configuration for an automated area scan."""

    area_name: str
    area: str
    area_type: str
    min_acres: float = Field(..., gt=0)
    max_acres: float = Field(..., gt=0)
    max_price: float = Field(..., ge=0)
    discount_threshold: float = Field(
        ..., ge=0, le=1, description="e.g. 0.20 = 20% below average"
    )
    max_drive_time_min: Optional[float] = Field(default=None, gt=0)
    schedule: str = Field(..., description='"daily", "6h", "12h", or "weekly"')


class ScanResult(_Base):
    """Result of executing an area scan."""

    scan_id: str
    area_name: str
    properties_found: int = Field(..., ge=0)
    underpriced_count: int = Field(..., ge=0)
    outskirts_count: int = Field(..., ge=0)
    timestamp: datetime
    duration_seconds: float = Field(..., ge=0)
    config: ScanConfig
    properties: List[Property] = Field(default_factory=list)


class MapMarker(_Base):
    """A marker for displaying a property on a map."""

    property_id: str
    lat: float = Field(..., ge=-90, le=90)
    lon: float = Field(..., ge=-180, le=180)
    price: float = Field(..., ge=0)
    acres: float = Field(..., gt=0)
    price_per_acre: float = Field(..., ge=0)
    label: str
    underprice_score: Optional[float] = Field(default=None, ge=0, le=100)
    is_saved: bool = False
    is_outskirts: bool = False


class SavedProperty(_Base):
    """A property the user has saved/liked, with notes."""

    property_id: str
    saved_date: datetime
    notes: str = ""
    property: Property
