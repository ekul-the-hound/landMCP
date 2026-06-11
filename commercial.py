"""Pydantic models for commercial real-estate listings (Crexi.com).

The original :mod:`models.property` schema is land-specific: ``acres`` and
``price_per_acre`` are *required*, the config is ``strict`` + ``extra="forbid"``,
and there is no place for square footage, cap rate, NOI, loading docks, etc.

Crexi lists industrial, office, retail and land assets that are measured in
**square feet** (land in acres) and priced on cap rate / NOI. Rather than
forcing those listings through the land schema (which would mean inventing fake
acreage and dropping the fields that matter), commercial listings get their own
models here.

Design choices that differ from the land models on purpose:

* ``extra="ignore"`` instead of ``forbid`` — Crexi markup drifts, and a scraper
  that raises on an unexpected key is brittle. Unknown keys are dropped.
* ``strict=False`` — scraped values arrive as strings ("$1,250,000", "12,500
  SF"); we coerce in the scraper, but lenient validation is a safety net.
* Only ``property_id``, ``price`` and ``listing_url`` are required. Every other
  field is optional so a sparse listing card still validates into a model.
"""

from __future__ import annotations

from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, ConfigDict, Field, field_serializer


class _CommercialBase(BaseModel):
    """Shared config for commercial models.

    Lenient on input (coercion + ignore unknown keys) but still serializes
    datetimes to ISO 8601 like the land models do.
    """

    model_config = ConfigDict(
        strict=False,
        validate_assignment=True,
        extra="ignore",
    )

    @field_serializer("*", when_used="json", check_fields=False)
    def _serialize_datetimes(self, value: object) -> object:
        if isinstance(value, datetime):
            return value.isoformat()
        return value


class CommercialProperty(_CommercialBase):
    """A commercial listing from Crexi (industrial / office / land / retail).

    The "lite" tier returned by search methods. ``square_feet`` is the primary
    size measure for industrial/office; ``acres`` is populated for land
    parcels. ``price_per_sf`` is computed by the scraper when both price and
    square footage are present.
    """

    # -- identity / required -------------------------------------------------
    property_id: str = Field(..., description="Unique identifier (Crexi listing id)")
    price: float = Field(..., ge=0)
    listing_url: str = Field(..., description="Canonical Crexi listing URL")

    # -- size / pricing ------------------------------------------------------
    square_feet: Optional[float] = Field(default=None, ge=0)
    price_per_sf: Optional[float] = Field(default=None, ge=0)
    acres: Optional[float] = Field(
        default=None, ge=0, description="Populated for land parcels"
    )
    price_per_acre: Optional[float] = Field(default=None, ge=0)

    # -- investment metrics --------------------------------------------------
    cap_rate: Optional[float] = Field(
        default=None, description="Capitalization rate as a percent, e.g. 6.5"
    )
    noi: Optional[float] = Field(
        default=None, description="Net operating income (annual, USD)"
    )
    year_built: Optional[int] = Field(default=None, ge=0)

    # -- location ------------------------------------------------------------
    address: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    zip_code: Optional[str] = None
    lat: Optional[float] = Field(default=None, ge=-90, le=90)
    lon: Optional[float] = Field(default=None, ge=-180, le=180)

    # -- broker --------------------------------------------------------------
    broker_name: Optional[str] = None
    broker_phone: Optional[str] = None

    # -- classification ------------------------------------------------------
    property_type: str = Field(
        ..., description='"industrial", "office", "land", "retail", ...'
    )
    sub_type: Optional[str] = Field(
        default=None,
        description=(
            'e.g. "warehouse"/"distribution"/"flex" (industrial), '
            '"office_building"/"medical"/"mixed" (office)'
        ),
    )

    # -- misc list-view extras ----------------------------------------------
    title: Optional[str] = None
    status: Optional[str] = None
    images: List[str] = Field(default_factory=list)
    source: str = Field(default="crexi", description="Originating site")
    found_date: Optional[datetime] = None


class CommercialPropertyDetail(CommercialProperty):
    """Full detail-page view for a commercial listing.

    Extends :class:`CommercialProperty` with the disclosure / physical-plant
    fields scraped from an individual property page. All optional so a sparse
    detail scrape still validates.
    """

    # -- narrative -----------------------------------------------------------
    description: Optional[str] = None

    # -- financials / disclosures -------------------------------------------
    tax_assessment: Optional[float] = None
    annual_taxes: Optional[float] = None
    utility_costs: Optional[float] = None
    insurance_costs: Optional[float] = None
    maintenance_costs: Optional[float] = None

    # -- condition / legal ---------------------------------------------------
    recent_renovations: Optional[str] = None
    environmental_issues: Optional[str] = None
    easements: Optional[List[str]] = None
    flood_zone: Optional[str] = None
    zoning: Optional[str] = None

    # -- physical plant ------------------------------------------------------
    parking_spaces: Optional[int] = Field(default=None, ge=0)
    loading_docks: Optional[int] = Field(default=None, ge=0)
    ceiling_height: Optional[float] = Field(
        default=None, ge=0, description="Clear height in feet"
    )
    power_capacity: Optional[str] = Field(
        default=None, description="e.g. '2000A 480V 3-phase'"
    )
    rail_access: Optional[bool] = None
