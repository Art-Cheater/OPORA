"""Репозиторий дефектов."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import or_
from sqlalchemy.orm import contains_eager, joinedload, load_only, noload

from app.core.numbering import next_prefixed_number
from app.extensions import db
from app.models.defects.defect import Defect
from app.models.defects.defect_category import DefectCategory
from app.models.defects.defect_status import DefectStatus
from app.models.maps.work_map_point import WorkMapPoint
from app.modules.requests.repositories import RequestRepository


@dataclass
class DefectFilter:
    q: str = ""
    number: str = ""
    district: str = ""
    status_id: str = ""
    category_id: str = ""
    sort_by: str = "reported_date"
    sort_dir: str = "desc"


class DefectRepository:
    SORT_FIELDS = {
        "created_at": Defect.created_at,
        "reported_date": Defect.reported_date,
        "updated_at": Defect.updated_at,
        "number": Defect.number,
        "address": Defect.address,
        "status_id": Defect.status_id,
        "district": Defect.district,
    }

    @staticmethod
    def get_by_id(defect_id: uuid.UUID | str) -> Defect | None:
        if isinstance(defect_id, str):
            try:
                defect_id = uuid.UUID(defect_id)
            except ValueError:
                return None
        return db.session.scalar(
            db.select(Defect)
            .options(
                joinedload(Defect.status),
                joinedload(Defect.category),
                joinedload(Defect.responsible),
                joinedload(Defect.executor),
                joinedload(Defect.completion_by),
            )
            .where(Defect.id == defect_id, Defect.active_filter())
        )

    @staticmethod
    def get_statuses() -> list[DefectStatus]:
        return list(
            db.session.scalars(
                db.select(DefectStatus)
                .where(DefectStatus.active_filter(), DefectStatus.is_active.is_(True))
                .order_by(DefectStatus.sort_order.asc())
            )
        )

    @staticmethod
    def get_status_by_code(code: str) -> DefectStatus | None:
        return db.session.scalar(
            db.select(DefectStatus).where(
                DefectStatus.code == code,
                DefectStatus.active_filter(),
                DefectStatus.is_active.is_(True),
            )
        )

    @staticmethod
    def get_categories() -> list[DefectCategory]:
        return list(
            db.session.scalars(
                db.select(DefectCategory)
                .where(DefectCategory.active_filter(), DefectCategory.is_active.is_(True))
                .order_by(DefectCategory.sort_order.asc())
            )
        )

    @staticmethod
    def next_number() -> str:
        return next_prefixed_number(Defect, "DF")

    @classmethod
    def paginated_list(cls, filters: DefectFilter, page: int = 1, per_page: int = 20):
        stmt = (
            db.select(Defect)
            .where(Defect.active_filter())
            .join(Defect.status)
            .options(
                load_only(
                    Defect.id,
                    Defect.number,
                    Defect.address,
                    Defect.district,
                    Defect.pp,
                    Defect.description,
                    Defect.status_id,
                    Defect.category_id,
                    Defect.created_at,
                    Defect.reported_date,
                    Defect.reported_time,
                    Defect.responsible_id,
                    Defect.executor_id,
                ),
                contains_eager(Defect.status),
                joinedload(Defect.category),
                joinedload(Defect.responsible),
                joinedload(Defect.executor),
                noload(Defect.history),
            )
        )
        if filters.q:
            q = f"%{filters.q.strip()}%"
            stmt = stmt.where(
                or_(
                    Defect.number.ilike(q),
                    Defect.address.ilike(q),
                    Defect.description.ilike(q),
                )
            )
        if filters.number:
            stmt = stmt.where(Defect.number.ilike(f"%{filters.number.strip()}%"))
        if filters.district:
            stmt = stmt.where(Defect.district.ilike(f"%{filters.district.strip()}%"))
        if filters.status_id:
            try:
                stmt = stmt.where(Defect.status_id == uuid.UUID(filters.status_id))
            except ValueError:
                pass
        if filters.category_id:
            try:
                stmt = stmt.where(Defect.category_id == uuid.UUID(filters.category_id))
            except ValueError:
                pass
        if filters.sort_by == "number":
            from app.core.numbering import sql_number_sort_keys

            year_expr, seq_expr, raw = sql_number_sort_keys(Defect.number)
            if filters.sort_dir == "desc":
                stmt = stmt.order_by(year_expr.desc(), seq_expr.desc(), raw.desc(), Defect.reported_date.desc())
            else:
                stmt = stmt.order_by(year_expr.asc(), seq_expr.asc(), raw.asc(), Defect.reported_date.desc())
        elif filters.sort_by == "reported_date":
            date_col = Defect.reported_date
            time_col = Defect.reported_time
            if filters.sort_dir == "desc":
                stmt = stmt.order_by(
                    date_col.desc().nulls_last(),
                    time_col.desc().nulls_last(),
                    Defect.created_at.desc(),
                )
            else:
                stmt = stmt.order_by(
                    date_col.asc().nulls_last(),
                    time_col.asc().nulls_last(),
                    Defect.created_at.asc(),
                )
        else:
            sort_col = cls.SORT_FIELDS.get(filters.sort_by, Defect.created_at)
            sort_expr = sort_col.desc() if filters.sort_dir == "desc" else sort_col.asc()
            stmt = stmt.order_by(sort_expr, Defect.created_at.desc())
        return db.paginate(stmt, page=page, per_page=per_page, error_out=False)

    @staticmethod
    def get_masters():
        return RequestRepository.get_masters()

    @classmethod
    def map_points(cls, filters: DefectFilter | None = None, *, limit: int = 500, bbox=None) -> list[dict]:
        flt = filters or DefectFilter()
        stmt = (
            db.select(Defect)
            .options(load_only(Defect.id, Defect.number, Defect.address, Defect.latitude, Defect.longitude, Defect.status_id))
            .join(DefectStatus, Defect.status_id == DefectStatus.id)
            .where(
                Defect.active_filter(),
                Defect.latitude.isnot(None),
                Defect.longitude.isnot(None),
            )
        )
        if bbox:
            min_lat, max_lat, min_lon, max_lon = bbox
            stmt = stmt.where(
                Defect.latitude >= min_lat,
                Defect.latitude <= max_lat,
                Defect.longitude >= min_lon,
                Defect.longitude <= max_lon,
            )
        if flt.q:
            q = f"%{flt.q.strip()}%"
            stmt = stmt.where(
                or_(
                    Defect.number.ilike(q),
                    Defect.address.ilike(q),
                    Defect.description.ilike(q),
                )
            )
        if flt.number:
            stmt = stmt.where(Defect.number.ilike(f"%{flt.number.strip()}%"))
        if flt.district:
            stmt = stmt.where(Defect.district.ilike(f"%{flt.district.strip()}%"))
        if flt.status_id:
            try:
                stmt = stmt.where(Defect.status_id == uuid.UUID(flt.status_id))
            except ValueError:
                pass
        if flt.category_id:
            try:
                stmt = stmt.where(Defect.category_id == uuid.UUID(flt.category_id))
            except ValueError:
                pass
        items = list(db.session.scalars(stmt.limit(limit)))
        extras_by_entity: dict[str, list[WorkMapPoint]] = {}
        if items:
            extra_stmt = (
                db.select(WorkMapPoint)
                .where(
                    WorkMapPoint.entity_type == "defect",
                    WorkMapPoint.entity_id.in_([item.id for item in items]),
                    WorkMapPoint.active_filter(),
                )
                .order_by(WorkMapPoint.entity_id, WorkMapPoint.sequence)
            )
            for point in db.session.scalars(extra_stmt):
                extras_by_entity.setdefault(str(point.entity_id), []).append(point)
        points = []
        for item in items:
            extras = extras_by_entity.get(str(item.id), [])
            if extras:
                for point in extras:
                    points.append({"id": f"defect:{item.id}:point:{point.sequence}", "entity_id": str(item.id), "entity_type": "defect", "type": "defect", "number": item.number, "address": point.address_part, "parent_address": item.address, "lat": float(point.latitude), "lng": float(point.longitude), "url": f"/defects/{item.id}", "is_multi_point": len(extras) > 1, "point_count": len(extras), "point_sequence": point.sequence, "is_primary": point.is_primary, "confidence": point.confidence})
                continue
            points.append(
                {
                    "id": str(item.id),
                    "entity_type": "defect",
                    "type": "defect",
                    "number": item.number,
                    "address": item.address,
                    "lat": float(item.latitude),
                    "lng": float(item.longitude),
                    "url": f"/defects/{item.id}",
                }
            )
        return points
