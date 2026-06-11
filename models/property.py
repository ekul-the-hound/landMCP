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


# --------------------------------------------------------------------------
# Nested sub-models for the full Land.com schema
#
# Every field is optional with a None/empty default so that missing data in a
# raw payload never raises. These are used by the richer Property tiers below.
# --------------------------------------------------------------------------
class Phones(_Base):
    """Broker/listing phone numbers."""

    office: Optional[str] = None
    cell: Optional[str] = None
    fax: Optional[str] = None
    toll_free: Optional[str] = None
    preferred: Optional[str] = None
    listing: Optional[str] = None


class MediaLinks(_Base):
    """Property media links (video tours, etc.)."""

    youtube: Optional[str] = None
    matterport: Optional[str] = None
    vimeo: Optional[str] = None
    kuula: Optional[str] = None
    virtual_tour_link: Optional[str] = None


class SocialMedia(_Base):
    """Broker/company social-media links."""

    video: Optional[str] = None
    linkedin: Optional[str] = None
    facebook: Optional[str] = None
    instagram: Optional[str] = None


class BrokerMedia(_Base):
    """Broker-specific media links."""

    youtube: Optional[str] = None
    matterport: Optional[str] = None
    vimeo: Optional[str] = None
    kuula: Optional[str] = None


class Attachment(_Base):
    """A downloadable document attached to a listing."""

    caption: Optional[str] = None
    url: Optional[str] = None
    filename: Optional[str] = None


class PriceHistoryEntry(_Base):
    """One row of a property's price history."""

    date: Optional[str] = None
    price: Optional[float] = None
    price_delta: Optional[float] = None


class LandStarAward(_Base):
    """A LandStar award (quarter/year)."""

    quarter: Optional[int] = None
    year: Optional[int] = None


class Property(_Base):
    """Core property data for a single land listing (the "lite" tier).

    Includes the original minimal fields (kept for backward compatibility with
    the analyzer, repositories, and dashboard) plus the commonly-useful new
    fields from the full Land.com schema. The heavier nested objects live on
    :class:`PropertyFull` / :class:`PropertyDetails`.
    """

    # -- original minimal fields (do not rename: code depends on these) ----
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

    # -- new "lite" fields: cheap, commonly shown in lists -----------------
    title: Optional[str] = None
    price_display: Optional[str] = None
    short_price: Optional[str] = None
    price_change_amount: Optional[float] = None
    price_change_percentage: Optional[float] = None
    acres_display: Optional[str] = None
    beds: Optional[int] = None
    baths: Optional[int] = None
    half_baths: Optional[int] = None
    home_sqft: Optional[int] = None
    property_types: Optional[str] = None
    property_type_bitmask: Optional[int] = None
    status: Optional[str] = None
    has_house: Optional[bool] = None
    listing_level: Optional[int] = None
    county: Optional[str] = None
    state_abbreviation: Optional[str] = None
    zip: Optional[str] = None
    lake: Optional[str] = None
    region_name: Optional[str] = None
    image_count: Optional[int] = None
    has_video: Optional[bool] = None
    has_virtual_tour: Optional[bool] = None


class PropertyFull(Property):
    """The complete Land.com property schema.

    Adds every remaining field from the full payload: internal IDs, dates,
    extended broker/contact info, flags, the full auction block, and the nested
    objects (phones, media, social, attachments, price history, awards). All
    optional so partial payloads (e.g. from free direct scraping) validate.
    """

    # -- internal IDs ------------------------------------------------------
    laf_property_id: Optional[int] = None
    lw_property_id: Optional[int] = None
    mls_id: Optional[str] = None
    parcel_id: Optional[str] = None
    geocode_accuracy: Optional[int] = None
    account_id: Optional[int] = None
    seller_id: Optional[int] = None

    # -- dates -------------------------------------------------------------
    insert_date: Optional[str] = None
    listing_date: Optional[str] = None
    last_updated: Optional[str] = None

    # -- extended broker / contact ----------------------------------------
    broker_company: Optional[str] = None
    broker_url: Optional[str] = None
    broker_website: Optional[str] = None
    broker_email: Optional[str] = None
    broker_license: Optional[str] = None
    broker_city: Optional[str] = None
    broker_state: Optional[str] = None

    # -- media / features --------------------------------------------------
    has_custom_map: Optional[bool] = None
    executive_summary: Optional[str] = None
    directions: Optional[str] = None
    external_link: Optional[str] = None
    disclaimer: Optional[str] = None
    third_party_map_url: Optional[str] = None

    # -- flags -------------------------------------------------------------
    is_diamond: Optional[bool] = None
    is_platinum: Optional[bool] = None
    is_gold: Optional[bool] = None
    is_showcase: Optional[bool] = None
    is_irrigated: Optional[bool] = None
    is_list_hub_listing: Optional[bool] = None

    # -- auction -----------------------------------------------------------
    auction_id: Optional[str] = None
    auction_title: Optional[str] = None
    auction_start_date: Optional[str] = None
    auction_end_date: Optional[str] = None
    auction_bidding_url: Optional[str] = None
    auction_info_url: Optional[str] = None
    auction_address: Optional[str] = None
    auction_city: Optional[str] = None
    auction_state: Optional[str] = None
    auction_timezone: Optional[str] = None
    auction_is_online_only: Optional[bool] = None

    # -- nested objects ----------------------------------------------------
    highlights: List[str] = Field(default_factory=list)
    phones: Optional[Phones] = None
    media: Optional[MediaLinks] = None
    social_media: Optional[SocialMedia] = None
    broker_media: Optional[BrokerMedia] = None
    attachments: List[Attachment] = Field(default_factory=list)
    uploaded_seller_files: Optional[List[Dict]] = None
    price_history: List[PriceHistoryEntry] = Field(default_factory=list)
    land_star_awards: List[LandStarAward] = Field(default_factory=list)


class PropertyDetails(PropertyFull):
    """Detail-page view: the full schema plus disclosure fields.

    Now inherits the complete schema from :class:`PropertyFull`. The original
    detail-only fields are retained for backward compatibility. Note that
    ``description`` and ``price_history`` are now inherited (price_history as a
    list of :class:`PriceHistoryEntry`); ``description`` is optional here so a
    sparse scrape still validates.
    """

    description: Optional[str] = None
    tax_history: List[Dict] = Field(default_factory=list)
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