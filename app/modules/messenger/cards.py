"""Карточки сущностей Опоры в сообщениях мессенджера."""

from __future__ import annotations

import uuid

from flask import url_for
from sqlalchemy.orm import load_only, noload

from app.extensions import db
from app.models.agreements.pole_agreement import PoleAgreement
from app.models.auth.constants import (
    PERM_AGREEMENTS_VIEW,
    PERM_CONTRACTS_VIEW,
    PERM_DEFECTS_VIEW,
    PERM_INQUIRIES_VIEW,
    PERM_OBJECTS_VIEW,
    PERM_PROJECTS_VIEW,
    PERM_REQUESTS_VIEW,
    PERM_TASKS_VIEW,
    PERM_WAYBILLS_VIEW,
    PERM_WAYBILLS_VIEW_OTHERS,
)
from app.models.contracts.contract import Contract
from app.models.inquiries.inquiry import Inquiry
from app.models.projects.project import Project
from app.modules.inquiries.access import can_access_inquiry, manages_mailbox

CARD_TYPES = {
    "request": {
        "label": "Заявка",
        "icon": "clipboard-check",
        "permission": PERM_REQUESTS_VIEW,
    },
    "defect": {
        "label": "Дефект",
        "icon": "exclamation-triangle",
        "permission": PERM_DEFECTS_VIEW,
        "alt_permission": PERM_REQUESTS_VIEW,
    },
    "task": {
        "label": "Задача",
        "icon": "check2-square",
        "permission": PERM_TASKS_VIEW,
    },
    "plan": {
        "label": "План",
        "icon": "calendar2-check",
        "permission": PERM_WAYBILLS_VIEW,
    },
    "object": {
        "label": "Объект",
        "icon": "geo-alt",
        "permission": PERM_OBJECTS_VIEW,
    },
    "waybill": {
        "label": "Путевой",
        "icon": "truck",
        "permission": PERM_WAYBILLS_VIEW,
    },
    "inquiry": {
        "label": "Письмо",
        "icon": "envelope",
        "permission": PERM_INQUIRIES_VIEW,
    },
    "contract": {
        "label": "Контракт",
        "icon": "file-earmark-text",
        "permission": PERM_CONTRACTS_VIEW,
    },
    "project": {
        "label": "Проект",
        "icon": "folder2-open",
        "permission": PERM_PROJECTS_VIEW,
    },
    "agreement": {
        "label": "Договор",
        "icon": "broadcast",
        "permission": PERM_AGREEMENTS_VIEW,
    },
}

PLAN_STATUS = {
    "draft": "черновик",
    "in_progress": "в работе",
    "completed": "завершён",
    "done": "завершён",
}


def _can(user, meta: dict) -> bool:
    if user.has_permission(meta["permission"]):
        return True
    alt = meta.get("alt_permission")
    return bool(alt and user.has_permission(alt))


def _clip(value: str | None, limit: int = 180) -> str:
    text = (value or "").strip()
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def card_meta(card_type: str) -> dict:
    return CARD_TYPES.get(card_type) or {"label": "Карточка", "icon": "link-45deg"}


def available_types(user) -> list[dict]:
    return [
        {"type": key, "label": meta["label"], "icon": meta["icon"]}
        for key, meta in CARD_TYPES.items()
        if _can(user, meta)
    ]


def snapshot_inquiry(inquiry: Inquiry) -> dict:
    sender = inquiry.from_name or inquiry.from_email or "Отправитель неизвестен"
    return {
        "type": "inquiry",
        "id": str(inquiry.id),
        "title": inquiry.subject or "(без темы)",
        "subtitle": sender,
        "url": url_for("inquiries.detail", inquiry_id=inquiry.id),
        "label": CARD_TYPES["inquiry"]["label"],
        "icon": CARD_TYPES["inquiry"]["icon"],
    }


def _card(meta: dict, entity_type: str, entity_id, title: str, subtitle: str, url: str) -> dict:
    return {
        "type": entity_type,
        "id": str(entity_id),
        "title": _clip(title, 240),
        "subtitle": _clip(subtitle),
        "url": url,
        "label": meta["label"],
        "icon": meta["icon"],
    }


def _sees_others_waybills(user) -> bool:
    return bool(user.is_admin or user.has_permission(PERM_WAYBILLS_VIEW_OTHERS))


def _resolve_operational(user, entity_type: str, entity_id: uuid.UUID, meta: dict) -> dict | None:
    if entity_type == "request":
        from app.models.requests.request import Request

        item = db.session.scalar(
            db.select(Request)
            .options(load_only(Request.id, Request.number, Request.title, Request.address))
            .where(Request.id == entity_id, Request.active_filter())
        )
        if item is None:
            return None
        return _card(
            meta,
            "request",
            item.id,
            f"{item.number} · {item.title}",
            item.address,
            url_for("requests.detail", request_id=item.id),
        )
    if entity_type == "defect":
        from app.models.defects.defect import Defect

        item = db.session.scalar(
            db.select(Defect)
            .options(load_only(Defect.id, Defect.number, Defect.description, Defect.address))
            .where(Defect.id == entity_id, Defect.active_filter())
        )
        if item is None:
            return None
        return _card(
            meta,
            "defect",
            item.id,
            f"{item.number} · {item.address}",
            item.description,
            url_for("defects.detail", defect_id=item.id),
        )
    if entity_type == "object":
        from app.models.work_objects.work_object import WorkObject

        item = db.session.scalar(
            db.select(WorkObject)
            .options(load_only(WorkObject.id, WorkObject.name, WorkObject.address, WorkObject.is_active))
            .where(WorkObject.id == entity_id, WorkObject.active_filter(), WorkObject.is_active.is_(True))
        )
        if item is None:
            return None
        return _card(
            meta,
            "object",
            item.id,
            item.name,
            item.address or "",
            url_for("objects.detail", object_id=item.id),
        )
    if entity_type == "waybill":
        from app.models.waybills.waybill import Waybill

        item = db.session.scalar(
            db.select(Waybill)
            .options(load_only(Waybill.id, Waybill.number, Waybill.work_date, Waybill.master_id))
            .where(Waybill.id == entity_id, Waybill.active_filter())
        )
        if item is None or (not _sees_others_waybills(user) and item.master_id != user.id):
            return None
        subtitle = item.work_date.strftime("%d.%m.%Y") if item.work_date else ""
        return _card(
            meta,
            "waybill",
            item.id,
            f"Путевой {item.number}",
            subtitle,
            url_for("waybills.detail", waybill_id=item.id),
        )
    if entity_type == "task":
        from app.models.tasks.assigned_task import AssignedTask
        from app.modules.tasks.services import TaskService

        item = db.session.scalar(
            db.select(AssignedTask)
            .options(load_only(AssignedTask.id, AssignedTask.number, AssignedTask.title, AssignedTask.address, AssignedTask.assignee_id))
            .where(AssignedTask.id == entity_id, AssignedTask.active_filter())
        )
        if item is None or not TaskService.can_view(user, item):
            return None
        return _card(
            meta,
            "task",
            item.id,
            f"{item.number} · {item.title}",
            item.address,
            url_for("tasks.detail", task_id=item.id),
        )
    if entity_type == "plan":
        from app.models.work_plans.work_plan import WorkPlan

        item = db.session.scalar(
            db.select(WorkPlan)
            .options(load_only(WorkPlan.id, WorkPlan.number, WorkPlan.status, WorkPlan.master_id))
            .where(WorkPlan.id == entity_id, WorkPlan.active_filter())
        )
        if item is None or (not _sees_others_waybills(user) and item.master_id != user.id):
            return None
        title = f"План {item.number}" if item.number else "План работ"
        return _card(
            meta,
            "plan",
            item.id,
            title,
            PLAN_STATUS.get(item.status, item.status),
            url_for("work_orders.plan_page", plan_id=item.id),
        )
    return None


def _search_operational(user, entity_type: str, query: str, *, limit: int) -> list[dict] | None:
    q = (query or "").strip()
    like = f"%{q}%" if q else None
    if entity_type == "request":
        from app.models.requests.request import Request

        stmt = db.select(Request.id).where(Request.active_filter())
        if like:
            stmt = stmt.where(
                db.or_(
                    Request.number.ilike(like),
                    Request.title.ilike(like),
                    Request.address.ilike(like),
                    Request.applicant_name.ilike(like),
                )
            )
        stmt = stmt.order_by(Request.created_at.desc()).limit(limit)
        return [card for item_id in db.session.scalars(stmt) if (card := resolve_card(user, "request", item_id))]
    if entity_type == "defect":
        from app.models.defects.defect import Defect

        stmt = db.select(Defect.id).where(Defect.active_filter())
        if like:
            stmt = stmt.where(
                db.or_(
                    Defect.number.ilike(like),
                    Defect.address.ilike(like),
                    Defect.description.ilike(like),
                )
            )
        stmt = stmt.order_by(Defect.created_at.desc()).limit(limit)
        return [card for item_id in db.session.scalars(stmt) if (card := resolve_card(user, "defect", item_id))]
    if entity_type == "object":
        from app.models.work_objects.work_object import WorkObject

        stmt = db.select(WorkObject.id).where(WorkObject.active_filter(), WorkObject.is_active.is_(True))
        if like:
            stmt = stmt.where(
                db.or_(WorkObject.name.ilike(like), WorkObject.address.ilike(like), WorkObject.contract_number.ilike(like))
            )
        stmt = stmt.order_by(WorkObject.created_at.desc()).limit(limit)
        return [card for item_id in db.session.scalars(stmt) if (card := resolve_card(user, "object", item_id))]
    if entity_type == "waybill":
        from app.models.waybills.waybill import Waybill

        stmt = db.select(Waybill.id).where(Waybill.active_filter())
        if not _sees_others_waybills(user):
            stmt = stmt.where(Waybill.master_id == user.id)
        if like:
            stmt = stmt.where(db.or_(Waybill.number.ilike(like), Waybill.comment.ilike(like)))
        stmt = stmt.order_by(Waybill.work_date.desc()).limit(limit)
        return [card for item_id in db.session.scalars(stmt) if (card := resolve_card(user, "waybill", item_id))]
    if entity_type == "task":
        from app.models.tasks.assigned_task import AssignedTask
        from app.modules.tasks.services import TaskService

        stmt = db.select(AssignedTask.id).where(AssignedTask.active_filter())
        if not TaskService.sees_all(user):
            stmt = stmt.where(AssignedTask.assignee_id == user.id)
        if like:
            stmt = stmt.where(
                db.or_(
                    AssignedTask.number.ilike(like),
                    AssignedTask.title.ilike(like),
                    AssignedTask.address.ilike(like),
                )
            )
        stmt = stmt.order_by(AssignedTask.created_at.desc()).limit(limit)
        return [card for item_id in db.session.scalars(stmt) if (card := resolve_card(user, "task", item_id))]
    if entity_type == "plan":
        from app.models.work_plans.work_plan import WorkPlan

        stmt = db.select(WorkPlan.id).where(WorkPlan.active_filter())
        if not _sees_others_waybills(user):
            stmt = stmt.where(WorkPlan.master_id == user.id)
        if like:
            stmt = stmt.where(WorkPlan.number.ilike(like))
        stmt = stmt.order_by(WorkPlan.created_at.desc()).limit(limit)
        return [card for item_id in db.session.scalars(stmt) if (card := resolve_card(user, "plan", item_id))]
    return None


def resolve_card(user, entity_type: str, entity_id: uuid.UUID) -> dict | None:
    meta = CARD_TYPES.get(entity_type)
    if meta is None or not _can(user, meta):
        return None
    extra = _resolve_operational(user, entity_type, entity_id, meta)
    if extra is not None or entity_type in {"request", "defect", "task", "plan", "object", "waybill"}:
        return extra
    if entity_type == "inquiry":
        inquiry = db.session.scalar(
            db.select(Inquiry)
            .options(
                load_only(
                    Inquiry.id,
                    Inquiry.subject,
                    Inquiry.from_name,
                    Inquiry.from_email,
                    Inquiry.assigned_to,
                ),
                noload(Inquiry.processor),
                noload(Inquiry.assignee),
                noload(Inquiry.forwarder),
            )
            .where(Inquiry.id == entity_id, Inquiry.deleted_at.is_(None))
        )
        if inquiry is None or not can_access_inquiry(user, inquiry):
            return None
        return snapshot_inquiry(inquiry)
    if entity_type == "contract":
        item = db.session.scalar(
            db.select(Contract)
            .options(load_only(Contract.id, Contract.number, Contract.title, Contract.contractor_name))
            .where(Contract.id == entity_id, Contract.active_filter())
        )
        if item is None:
            return None
        return {
            "type": "contract",
            "id": str(item.id),
            "title": f"{item.number} · {item.title}",
            "subtitle": item.contractor_name or "",
            "url": url_for("contracts.detail", contract_id=item.id),
            "label": meta["label"],
            "icon": meta["icon"],
        }
    if entity_type == "project":
        item = db.session.scalar(
            db.select(Project)
            .options(load_only(Project.id, Project.code, Project.name))
            .where(Project.id == entity_id, Project.active_filter())
        )
        if item is None:
            return None
        return {
            "type": "project",
            "id": str(item.id),
            "title": f"{item.code} · {item.name}",
            "subtitle": "",
            "url": url_for("projects.detail", project_id=item.id),
            "label": meta["label"],
            "icon": meta["icon"],
        }
    item = db.session.scalar(
        db.select(PoleAgreement)
        .options(
            load_only(
                PoleAgreement.id,
                PoleAgreement.title,
                PoleAgreement.number,
                PoleAgreement.customer_name,
            )
        )
        .where(PoleAgreement.id == entity_id, PoleAgreement.active_filter())
    )
    if item is None:
        return None
    subtitle = " · ".join(part for part in (item.number, item.customer_name) if part)
    return {
        "type": "agreement",
        "id": str(item.id),
        "title": item.title,
        "subtitle": subtitle,
        "url": url_for("agreements.detail", agreement_id=item.id),
        "label": meta["label"],
        "icon": meta["icon"],
    }


def search_cards(user, entity_type: str, query: str, *, limit: int = 8) -> list[dict]:
    meta = CARD_TYPES.get(entity_type)
    if meta is None or not _can(user, meta):
        return []
    operational = _search_operational(user, entity_type, query, limit=limit)
    if operational is not None:
        return operational
    limit = max(1, min(int(limit), 20))
    q = (query or "").strip()
    like = f"%{q}%" if q else None

    if entity_type == "inquiry":
        from app.modules.inquiries.repositories import InquiryFilter, InquiryRepository

        assigned_to = None if manages_mailbox(user) else user.id
        pagination = InquiryRepository.paginated_list(
            InquiryFilter(q=q),
            page=1,
            per_page=limit,
            assigned_to=assigned_to,
        )
        return [snapshot_inquiry(item) for item in pagination.items]

    if entity_type == "contract":
        stmt = db.select(Contract).options(
            load_only(Contract.id, Contract.number, Contract.title, Contract.contractor_name)
        ).where(Contract.active_filter())
        if like:
            stmt = stmt.where(
                db.or_(
                    Contract.number.ilike(like),
                    Contract.title.ilike(like),
                    Contract.contractor_name.ilike(like),
                )
            )
        stmt = stmt.order_by(Contract.updated_at.desc()).limit(limit)
        return [resolve_card(user, "contract", item.id) for item in db.session.scalars(stmt) if item]

    if entity_type == "project":
        stmt = db.select(Project).options(
            load_only(Project.id, Project.code, Project.name)
        ).where(Project.active_filter())
        if like:
            stmt = stmt.where(
                db.or_(Project.code.ilike(like), Project.name.ilike(like))
            )
        stmt = stmt.order_by(Project.updated_at.desc()).limit(limit)
        return [resolve_card(user, "project", item.id) for item in db.session.scalars(stmt) if item]

    stmt = db.select(PoleAgreement).options(
        load_only(
            PoleAgreement.id,
            PoleAgreement.title,
            PoleAgreement.number,
            PoleAgreement.customer_name,
        )
    ).where(PoleAgreement.active_filter())
    if like:
        stmt = stmt.where(
            db.or_(
                PoleAgreement.title.ilike(like),
                PoleAgreement.number.ilike(like),
                PoleAgreement.customer_name.ilike(like),
            )
        )
    stmt = stmt.order_by(PoleAgreement.created_at.desc()).limit(limit)
    return [resolve_card(user, "agreement", item.id) for item in db.session.scalars(stmt) if item]
