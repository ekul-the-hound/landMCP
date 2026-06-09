"""SQLAlchemy ORM models for the Land.com database.

JSON-shaped fields (amenities, images, boundary_polygon, config) are stored
as TEXT containing JSON, since SQLite has no native array/JSON column type
that round-trips cleanly across drivers. Repositories handle (de)serialization.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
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
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=_utcnow, onupdate=_utcnow
    )

    def __repr__(self) -> str:  # pragma: no cover - debug aid
        return f"<PropertyModel {self.property_id} ${self.price:,.0f} {self.acres}ac>"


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
