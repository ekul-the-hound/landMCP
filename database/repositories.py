"""Data-access layer (repositories) for the Land.com database.

Repositories wrap an AsyncSession and translate between the ORM models and
query operations. They do not open their own transactions; the caller owns
the session lifecycle (see DatabaseSession.session()).
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import List, Optional

from sqlalchemy import delete as sa_delete
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import structlog

from database.models import (
    CommercialPropertyModel,
    PropertyModel,
    SavedPropertyModel,
    ScanModel,
)
from models.property import SearchQuery

logger = structlog.get_logger(__name__)


class PropertyRepository:
    """CRUD and query operations for properties."""

    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def get_by_id(self, property_id: str) -> Optional[PropertyModel]:
        result = await self._s.execute(
            select(PropertyModel).where(PropertyModel.property_id == property_id)
        )
        return result.scalar_one_or_none()

    async def get_all(self) -> List[PropertyModel]:
        result = await self._s.execute(select(PropertyModel))
        return list(result.scalars().all())

    async def search(self, query: SearchQuery) -> List[PropertyModel]:
        """Filter properties by the structured SearchQuery.

        Area matching is a case-insensitive substring on area_name OR city,
        since 'area' can be a county, city, or region label.
        """
        stmt = select(PropertyModel)

        if query.area:
            like = f"%{query.area}%"
            stmt = stmt.where(
                (PropertyModel.area_name.ilike(like))
                | (PropertyModel.city.ilike(like))
            )
        if query.min_acres is not None:
            stmt = stmt.where(PropertyModel.acres >= query.min_acres)
        if query.max_acres is not None:
            stmt = stmt.where(PropertyModel.acres <= query.max_acres)
        if query.min_price is not None:
            stmt = stmt.where(PropertyModel.price >= query.min_price)
        if query.max_price is not None:
            stmt = stmt.where(PropertyModel.price <= query.max_price)
        if query.property_types:
            stmt = stmt.where(PropertyModel.property_type.in_(query.property_types))

        result = await self._s.execute(stmt)
        rows = list(result.scalars().all())
        logger.debug("property_search", area=query.area, results=len(rows))
        return rows

    async def get_by_area(self, area: str) -> List[PropertyModel]:
        like = f"%{area}%"
        result = await self._s.execute(
            select(PropertyModel).where(
                (PropertyModel.area_name.ilike(like))
                | (PropertyModel.city.ilike(like))
            )
        )
        return list(result.scalars().all())

    async def get_underpriced(
        self, area: str, discount_threshold: float
    ) -> List[PropertyModel]:
        """Return properties in an area priced at least `discount_threshold`
        below the area's average price-per-acre.

        Note: this computes the average in Python over the area subset. The
        underprice *score* itself lives in the analyzer service; this is a
        coarse DB-level filter.
        """
        rows = await self.get_by_area(area)
        if not rows:
            return []
        avg_ppa = sum(r.price_per_acre for r in rows) / len(rows)
        cutoff = avg_ppa * (1.0 - discount_threshold)
        underpriced = [r for r in rows if r.price_per_acre <= cutoff]
        logger.debug(
            "get_underpriced",
            area=area,
            avg_ppa=avg_ppa,
            cutoff=cutoff,
            matched=len(underpriced),
        )
        return underpriced

    async def get_outskirts(
        self, city: str, max_drive_time: float
    ) -> List[PropertyModel]:
        """Return properties near a city.

        LIMITATION: drive time is not stored on PropertyModel; it is computed
        by the location service at query time. This method returns the city's
        candidate properties, which the location service then filters by
        `max_drive_time`. The parameter is accepted for interface symmetry.
        """
        logger.debug("get_outskirts", city=city, max_drive_time=max_drive_time)
        return await self.get_by_area(city)

    async def add(self, property_obj: PropertyModel) -> PropertyModel:
        self._s.add(property_obj)
        await self._s.flush()
        logger.debug("property_added", property_id=property_obj.property_id)
        return property_obj

    async def update(self, property_obj: PropertyModel) -> PropertyModel:
        merged = await self._s.merge(property_obj)
        await self._s.flush()
        logger.debug("property_updated", property_id=merged.property_id)
        return merged

    async def delete(self, property_id: str) -> bool:
        result = await self._s.execute(
            sa_delete(PropertyModel).where(
                PropertyModel.property_id == property_id
            )
        )
        deleted = result.rowcount > 0
        logger.debug("property_deleted", property_id=property_id, deleted=deleted)
        return deleted


class SavedPropertyRepository:
    """Operations for saved/liked properties."""

    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def get_by_property_id(
        self, property_id: str
    ) -> Optional[SavedPropertyModel]:
        result = await self._s.execute(
            select(SavedPropertyModel).where(
                SavedPropertyModel.property_id == property_id
            )
        )
        return result.scalar_one_or_none()

    async def get_all(self) -> List[SavedPropertyModel]:
        result = await self._s.execute(select(SavedPropertyModel))
        return list(result.scalars().all())

    async def get_by_user(self, user_id: str) -> List[SavedPropertyModel]:
        """LIMITATION: there is no user column in the current schema (the app
        is single-user). This returns all saved properties regardless of
        `user_id`. Add a user_id column to SavedPropertyModel to make this
        meaningful in a multi-user deployment.
        """
        logger.warning("get_by_user_unsupported", user_id=user_id)
        return await self.get_all()

    async def add(self, property_id: str, notes: str = "") -> SavedPropertyModel:
        existing = await self.get_by_property_id(property_id)
        if existing is not None:
            existing.notes = notes
            existing.saved_date = datetime.now(timezone.utc)
            await self._s.flush()
            logger.debug("saved_property_updated", property_id=property_id)
            return existing
        saved = SavedPropertyModel(property_id=property_id, notes=notes)
        self._s.add(saved)
        await self._s.flush()
        logger.debug("saved_property_added", property_id=property_id)
        return saved

    async def remove(self, property_id: str) -> bool:
        result = await self._s.execute(
            sa_delete(SavedPropertyModel).where(
                SavedPropertyModel.property_id == property_id
            )
        )
        removed = result.rowcount > 0
        logger.debug("saved_property_removed", property_id=property_id, removed=removed)
        return removed

    async def update_notes(
        self, property_id: str, notes: str
    ) -> Optional[SavedPropertyModel]:
        saved = await self.get_by_property_id(property_id)
        if saved is None:
            logger.warning("update_notes_not_found", property_id=property_id)
            return None
        saved.notes = notes
        await self._s.flush()
        logger.debug("saved_notes_updated", property_id=property_id)
        return saved


class ScanRepository:
    """Operations for scan records."""

    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def get_by_id(self, scan_id: str) -> Optional[ScanModel]:
        result = await self._s.execute(
            select(ScanModel).where(ScanModel.scan_id == scan_id)
        )
        return result.scalar_one_or_none()

    async def get_all(self) -> List[ScanModel]:
        result = await self._s.execute(select(ScanModel))
        return list(result.scalars().all())

    async def get_by_area(self, area_name: str) -> List[ScanModel]:
        result = await self._s.execute(
            select(ScanModel).where(ScanModel.area_name == area_name)
        )
        return list(result.scalars().all())

    async def add(self, scan: ScanModel) -> ScanModel:
        self._s.add(scan)
        await self._s.flush()
        logger.debug("scan_added", scan_id=scan.scan_id)
        return scan


class CommercialPropertyRepository:
    """CRUD and query operations for commercial listings (Crexi / LoopNet).

    Mirrors PropertyRepository but keyed on ``row_key`` = "{source}:{property_id}"
    so the same listing id from two sources is stored as two rows (no cross-source
    dedup — price discrepancies between sources are intentionally preserved).
    """

    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    @staticmethod
    def row_key(source: str, property_id: str) -> str:
        return f"{source}:{property_id}"

    async def get_by_row_key(self, row_key: str) -> Optional[CommercialPropertyModel]:
        result = await self._s.execute(
            select(CommercialPropertyModel).where(
                CommercialPropertyModel.row_key == row_key
            )
        )
        return result.scalar_one_or_none()

    async def get_all(self) -> List[CommercialPropertyModel]:
        result = await self._s.execute(select(CommercialPropertyModel))
        return list(result.scalars().all())

    async def get_by_area(self, area: str) -> List[CommercialPropertyModel]:
        result = await self._s.execute(
            select(CommercialPropertyModel).where(
                CommercialPropertyModel.area_name == area
            )
        )
        return list(result.scalars().all())

    async def get_by_source(self, source: str) -> List[CommercialPropertyModel]:
        result = await self._s.execute(
            select(CommercialPropertyModel).where(
                CommercialPropertyModel.source == source
            )
        )
        return list(result.scalars().all())

    async def upsert(
        self, model: CommercialPropertyModel
    ) -> CommercialPropertyModel:
        """Insert or update by ``row_key`` (uses merge on the unique handle).

        The caller is expected to have set ``row_key``. Existing rows are
        updated in place so re-running a search refreshes price/fields rather
        than erroring on the unique constraint.
        """
        existing = await self.get_by_row_key(model.row_key)
        if existing is None:
            self._s.add(model)
            await self._s.flush()
            logger.debug("commercial_added", row_key=model.row_key)
            return model
        # Update mutable fields on the existing row.
        for col in (
            "price", "listing_url", "square_feet", "price_per_sf", "acres",
            "price_per_acre", "cap_rate", "noi", "year_built", "address",
            "city", "state", "zip_code", "lat", "lon", "broker_name",
            "broker_phone", "property_type", "sub_type", "title", "status",
            "images", "area_name", "found_date",
        ):
            setattr(existing, col, getattr(model, col))
        await self._s.flush()
        logger.debug("commercial_updated", row_key=model.row_key)
        return existing

    async def delete(self, row_key: str) -> bool:
        result = await self._s.execute(
            sa_delete(CommercialPropertyModel).where(
                CommercialPropertyModel.row_key == row_key
            )
        )
        return result.rowcount > 0
