"""SQLAlchemy ORM models for the Land.com database.

JSON-shaped fields (amenities, images, boundary_polygon, config) are stored
as TEXT containing JSON, since SQLite has no native array/JSON column type
that round-trips cleanly across drivers. Repositories handle (de)serialization.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""


class PropertyModel(Base):
    __tablename__ = "properties"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    property_id: Mapped[str] = mapped_column(
        String(100), unique=True, index=True, nullable=False
    )
    price: Mapped[float] = mapped_column(Float, nullable=False)
    acres: Mapped[float] = mapped_column(Float, nullable=False)
    price_per_acre: Mapped[float] = mapped_column(Float, nullable=False)
    lat: Mapped[float] = mapped_column(Float, nullable=False)
    lon: Mapped[float] = mapped_column(Float, nullable=False)
    address: Mapped[str] = mapped_column(String(500), default="")
    city: Mapped[str] = mapped_column(String(100), default="", index=True)
    state: Mapped[str] = mapped_column(String(50), default="")
    zip_code: Mapped[str] = mapped_column(String(20), default="")
    listing_url: Mapped[str] = mapped_column(String(500), default="")
    broker_name: Mapped[str] = mapped_column(String(200), default="")
    broker_phone: Mapped[str] = mapped_column(String(50), default="")
    amenities: Mapped[str] = mapped_column(Text, default="[]")  # JSON array
    images: Mapped[str] = mapped_column(Text, default="[]")  # JSON array
    boundary_polygon: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON array
    utilities: Mapped[str | None] = mapped_column(String(200), nullable=True)
    zoning: Mapped[str | None] = mapped_column(String(100), nullable=True)
    year_built: Mapped[int | None] = mapped_column(Integer, nullable=True)
    lot_shape: Mapped[str | None] = mapped_column(String(50), nullable=True)
    property_type: Mapped[str] = mapped_column(String(50), default="", index=True)
    found_date: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    area_name: Mapped[str | None] = mapped_column(String(100), nullable=True, index=True)

    # -- extended full-schema columns (all nullable; populated when available)
    title: Mapped[str | None] = mapped_column(Text, nullable=True)
    price_display: Mapped[str | None] = mapped_column(String(50), nullable=True)
    short_price: Mapped[str | None] = mapped_column(String(50), nullable=True)
    price_change_amount: Mapped[float | None] = mapped_column(Float, nullable=True)
    price_change_percentage: Mapped[float | None] = mapped_column(Float, nullable=True)
    price_history_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    acres_display: Mapped[str | None] = mapped_column(String(50), nullable=True)
    beds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    baths: Mapped[int | None] = mapped_column(Integer, nullable=True)
    half_baths: Mapped[int | None] = mapped_column(Integer, nullable=True)
    home_sqft: Mapped[int | None] = mapped_column(Integer, nullable=True)
    property_types: Mapped[str | None] = mapped_column(String(200), nullable=True)
    property_type_bitmask: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str | None] = mapped_column(String(50), nullable=True)
    has_house: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    listing_level: Mapped[int | None] = mapped_column(Integer, nullable=True)
    county: Mapped[str | None] = mapped_column(String(100), nullable=True)
    state_abbreviation: Mapped[str | None] = mapped_column(String(10), nullable=True)
    lake: Mapped[str | None] = mapped_column(String(100), nullable=True)
    region_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    laf_property_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    lw_property_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    mls_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    parcel_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    geocode_accuracy: Mapped[int | None] = mapped_column(Integer, nullable=True)
    account_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    seller_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    insert_date: Mapped[str | None] = mapped_column(String(50), nullable=True)
    listing_date: Mapped[str | None] = mapped_column(String(50), nullable=True)
    last_updated: Mapped[str | None] = mapped_column(String(50), nullable=True)
    broker_company: Mapped[str | None] = mapped_column(String(200), nullable=True)
    broker_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    broker_website: Mapped[str | None] = mapped_column(String(500), nullable=True)
    broker_email: Mapped[str | None] = mapped_column(String(200), nullable=True)
    broker_license: Mapped[str | None] = mapped_column(String(100), nullable=True)
    broker_city: Mapped[str | None] = mapped_column(String(100), nullable=True)
    broker_state: Mapped[str | None] = mapped_column(String(10), nullable=True)
    has_video: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    has_virtual_tour: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    has_custom_map: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    executive_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    directions: Mapped[str | None] = mapped_column(Text, nullable=True)
    external_link: Mapped[str | None] = mapped_column(String(500), nullable=True)
    disclaimer: Mapped[str | None] = mapped_column(Text, nullable=True)
    third_party_map_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    is_diamond: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    is_platinum: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    is_gold: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    is_showcase: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    is_irrigated: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    is_list_hub_listing: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    auction_is_online_only: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    auction_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    auction_title: Mapped[str | None] = mapped_column(String(200), nullable=True)
    auction_start_date: Mapped[str | None] = mapped_column(String(50), nullable=True)
    auction_end_date: Mapped[str | None] = mapped_column(String(50), nullable=True)
    auction_bidding_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    auction_info_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    auction_address: Mapped[str | None] = mapped_column(String(500), nullable=True)
    auction_city: Mapped[str | None] = mapped_column(String(100), nullable=True)
    auction_state: Mapped[str | None] = mapped_column(String(10), nullable=True)
    auction_timezone: Mapped[str | None] = mapped_column(String(50), nullable=True)
    phones_office: Mapped[str | None] = mapped_column(String(50), nullable=True)
    phones_cell: Mapped[str | None] = mapped_column(String(50), nullable=True)
    phones_fax: Mapped[str | None] = mapped_column(String(50), nullable=True)
    phones_toll_free: Mapped[str | None] = mapped_column(String(50), nullable=True)
    phones_preferred: Mapped[str | None] = mapped_column(String(50), nullable=True)
    phones_listing: Mapped[str | None] = mapped_column(String(50), nullable=True)
    image_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    highlights_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    media_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    social_media_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    broker_media_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    attachments_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    uploaded_seller_files_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    land_star_awards_json: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=_utcnow, onupdate=_utcnow
    )

    def __repr__(self) -> str:  # pragma: no cover - debug aid
        return f"<PropertyModel {self.property_id} ${self.price:,.0f} {self.acres}ac>"


class CommercialPropertyModel(Base):
    """Persisted commercial listing (Crexi / LoopNet).

    Kept deliberately separate from PropertyModel: commercial listings are
    measured in square feet with cap rate / NOI rather than the required
    acreage of the land schema. The natural key is (source, property_id) — the
    same listing id can appear on both Crexi and LoopNet, and we intentionally
    keep both rows so price discrepancies between sources stay visible (no
    cross-source dedup). ``row_key`` stores "{source}:{property_id}" as the
    unique handle the tools use.
    """

    __tablename__ = "commercial_properties"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    row_key: Mapped[str] = mapped_column(
        String(160), unique=True, index=True, nullable=False
    )  # "{source}:{property_id}"
    property_id: Mapped[str] = mapped_column(String(120), index=True, nullable=False)
    source: Mapped[str] = mapped_column(String(40), index=True, nullable=False)

    price: Mapped[float] = mapped_column(Float, nullable=False)
    listing_url: Mapped[str] = mapped_column(String(500), default="")

    # size / pricing
    square_feet: Mapped[float | None] = mapped_column(Float, nullable=True)
    price_per_sf: Mapped[float | None] = mapped_column(Float, nullable=True)
    acres: Mapped[float | None] = mapped_column(Float, nullable=True)
    price_per_acre: Mapped[float | None] = mapped_column(Float, nullable=True)

    # investment metrics
    cap_rate: Mapped[float | None] = mapped_column(Float, nullable=True)
    noi: Mapped[float | None] = mapped_column(Float, nullable=True)
    year_built: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # location
    address: Mapped[str | None] = mapped_column(String(500), nullable=True)
    city: Mapped[str | None] = mapped_column(String(100), nullable=True, index=True)
    state: Mapped[str | None] = mapped_column(String(50), nullable=True)
    zip_code: Mapped[str | None] = mapped_column(String(20), nullable=True)
    lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    lon: Mapped[float | None] = mapped_column(Float, nullable=True)

    # broker
    broker_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    broker_phone: Mapped[str | None] = mapped_column(String(50), nullable=True)

    # classification
    property_type: Mapped[str] = mapped_column(String(50), default="", index=True)
    sub_type: Mapped[str | None] = mapped_column(String(50), nullable=True)

    # misc
    title: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str | None] = mapped_column(String(50), nullable=True)
    images: Mapped[str] = mapped_column(Text, default="[]")  # JSON array
    area_name: Mapped[str | None] = mapped_column(
        String(100), nullable=True, index=True
    )
    found_date: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=_utcnow, onupdate=_utcnow
    )

    def __repr__(self) -> str:  # pragma: no cover - debug aid
        return (
            f"<CommercialPropertyModel {self.row_key} "
            f"${self.price:,.0f} {self.property_type}>"
        )


class SavedPropertyModel(Base):
    __tablename__ = "saved_properties"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    property_id: Mapped[str] = mapped_column(
        String(100),
        ForeignKey("properties.property_id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    saved_date: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    notes: Mapped[str] = mapped_column(String(1000), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)

    def __repr__(self) -> str:  # pragma: no cover
        return f"<SavedPropertyModel {self.property_id}>"


class ScanModel(Base):
    __tablename__ = "scans"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scan_id: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    area_name: Mapped[str] = mapped_column(String(100), index=True, default="")
    properties_found: Mapped[int] = mapped_column(Integer, default=0)
    underpriced_count: Mapped[int] = mapped_column(Integer, default=0)
    outskirts_count: Mapped[int] = mapped_column(Integer, default=0)
    timestamp: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    duration_seconds: Mapped[float] = mapped_column(Float, default=0.0)
    config: Mapped[str] = mapped_column(Text, default="{}")  # JSON ScanConfig
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)

    def __repr__(self) -> str:  # pragma: no cover
        return f"<ScanModel {self.scan_id} {self.area_name}>"