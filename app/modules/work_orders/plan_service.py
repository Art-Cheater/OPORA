"""Планы работ мастера: черновик, состав, связанные работы по ПП, выполнение."""

from __future__ import annotations

import re
import uuid
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from flask import url_for
from sqlalchemy import case, select
from sqlalchemy.orm import joinedload, selectinload
from werkzeug.datastructures import FileStorage

from app.core.exceptions import NotFoundError, ValidationError
from app.extensions import db
from app.models.auth.constants import PERM_WAYBILLS_VIEW_OTHERS
from app.models.auth.user import User
from app.models.base import format_local_dt, utcnow
from app.models.defects.defect import Defect
from app.models.defects.defect_status import DefectStatus
from app.models.enums import EntityType
from app.models.files.attachment import Attachment
from app.models.requests.request import Request
from app.models.tasks.assigned_task import AssignedTask
from app.models.requests.request_status import RequestStatus
from app.models.work_plans.work_plan import WorkPlan
from app.models.work_plans.work_plan_history import WorkPlanHistory
from app.models.work_plans.work_plan_item import WorkPlanItem
from app.modules.defects.services import DefectService
from app.modules.defects.workflow import STATUS_IN_PROGRESS as DEFECT_IN_PROGRESS
from app.modules.defects.workflow import STATUS_OPEN as DEFECT_OPEN
from app.modules.requests.services import RequestService
from app.modules.requests.workflow import OPEN_STATUS_CODES

PLAN_DRAFT = "draft"
PLAN_IN_PROGRESS = "in_progress"
PLAN_COMPLETED = "completed"

ITEM_ACTIVE = "active"
ITEM_COMPLETED = "completed"
ITEM_EXCLUDED = "excluded"

ENTITY_REQUEST = "request"
ENTITY_DEFECT = "defect"
ENTITY_TASK = "task"
TYPE_LABELS = {ENTITY_REQUEST: "Заявка", ENTITY_DEFECT: "Дефект", ENTITY_TASK: "Задача"}

PLAN_STATUS_LABELS = {
    PLAN_DRAFT: "Черновик",
    PLAN_IN_PROGRESS: "В работе",
    PLAN_COMPLETED: "Завершён",
}
ITEM_RESULT_LABELS = {
    ITEM_ACTIVE: "В плане",
    ITEM_COMPLETED: "Выполнена",
    ITEM_EXCLUDED: "Исключена из плана",
}
EXCLUDE_REASONS = (
    ("no_access", "Нет доступа"),
    ("no_material", "Нет материала"),
    ("weather", "Погодные условия"),
    ("not_needed", "Работы не требуются"),
    ("other", "Иное"),
)
EXCLUDE_REASON_LABELS = dict(EXCLUDE_REASONS)
RELATED_LIMIT = 20


def normalize_pp(value: str | None) -> str:
    raw = (value or "").strip()
    if not raw:
        return ""
    lowered = " ".join(raw.casefold().split())
    lowered = re.sub(r"^пп[\s.:\-]*", "", lowered)
    return lowered.strip()


class WorkPlanService:
    @staticmethod
    def _fmt_dt(value) -> str:
        if value is None:
            return ""
        if isinstance(value, datetime):
            text = format_local_dt(value)
            return "" if text == "—" else text
        try:
            return value.strftime("%d.%m.%Y")
        except (AttributeError, TypeError, ValueError):
            return str(value)

    @staticmethod
    def _fmt_date(value) -> str:
        if value is None:
            return ""
        if isinstance(value, datetime):
            text = format_local_dt(value, "%d.%m.%Y")
            return "" if text == "—" else text
        try:
            return value.strftime("%d.%m.%Y")
        except (AttributeError, TypeError, ValueError):
            return str(value)

    @staticmethod
    def can_view_others(user: User) -> bool:
        return bool(user.is_admin or user.has_permission(PERM_WAYBILLS_VIEW_OTHERS))

    @classmethod
    def _log(
        cls,
        plan: WorkPlan,
        user_id: uuid.UUID,
        action: str,
        comment: str | None = None,
        *,
        item_id: uuid.UUID | None = None,
        details: dict | None = None,
    ) -> None:
        db.session.add(
            WorkPlanHistory(
                plan_id=plan.id,
                item_id=item_id,
                action=action,
                comment=comment,
                details=details,
                changed_by=user_id,
                created_by=user_id,
                updated_by=user_id,
            )
        )

    @classmethod
    def record_report_sent(cls, plan: WorkPlan, user: User, recipient_name: str) -> None:
        cls._log(
            plan,
            user.id,
            "report_sent",
            f"Отчёт по плану отправлен сотруднику {recipient_name}",
        )
        plan.updated_by = user.id
        db.session.commit()

    @classmethod
    def _load(cls, plan_id: uuid.UUID) -> WorkPlan:
        plan = db.session.scalar(
            select(WorkPlan)
            .options(
                joinedload(WorkPlan.master),
                selectinload(WorkPlan.items).joinedload(WorkPlanItem.request).joinedload(Request.status),
                selectinload(WorkPlan.items).joinedload(WorkPlanItem.request).joinedload(Request.journal),
                selectinload(WorkPlan.items).joinedload(WorkPlanItem.defect).joinedload(Defect.status),
                selectinload(WorkPlan.items).joinedload(WorkPlanItem.task),
                selectinload(WorkPlan.items).joinedload(WorkPlanItem.completed_by_user),
                selectinload(WorkPlan.items).joinedload(WorkPlanItem.excluded_by_user),
                selectinload(WorkPlan.history).joinedload(WorkPlanHistory.changed_by_user),
            )
            .where(WorkPlan.id == plan_id, WorkPlan.active_filter())
        )
        if plan is None:
            raise NotFoundError("План работ не найден.")
        return plan

    @classmethod
    def get_owned(cls, plan_id: uuid.UUID, user: User) -> WorkPlan:
        plan = cls._load(plan_id)
        if plan.master_id != user.id:
            raise ValidationError("Можно открывать только свои планы работ.")
        return plan

    @classmethod
    def get_readable(cls, plan_id: uuid.UUID, user: User) -> WorkPlan:
        """Свой план либо чужой, если в роли есть просмотр чужих планов."""
        plan = cls._load(plan_id)
        if plan.master_id != user.id and not cls.can_view_others(user):
            raise ValidationError("Можно открывать только свои планы работ.")
        return plan

    @classmethod
    def current_draft(cls, user: User) -> WorkPlan | None:
        return db.session.scalar(
            select(WorkPlan)
            .where(
                WorkPlan.master_id == user.id,
                WorkPlan.status == PLAN_DRAFT,
                WorkPlan.active_filter(),
            )
            .order_by(WorkPlan.created_at.desc())
        )

    @classmethod
    def get_or_create_draft(cls, user: User) -> WorkPlan:
        draft = cls.current_draft(user)
        if draft is not None:
            return cls.get_owned(draft.id, user)
        plan = WorkPlan(
            master_id=user.id,
            status=PLAN_DRAFT,
            created_by=user.id,
            updated_by=user.id,
        )
        db.session.add(plan)
        db.session.flush()
        cls._log(plan, user.id, "create", "Создан черновик плана работ")
        db.session.commit()
        return cls.get_owned(plan.id, user)

    @classmethod
    def next_number(cls) -> str:
        year = datetime.now(ZoneInfo("Europe/Moscow")).year
        token = f"ПР-{year}-"
        pattern = re.compile(rf"^{re.escape(token)}(\d+)$")
        numbers = db.session.scalars(select(WorkPlan.number).where(WorkPlan.number.like(f"{token}%"))).all()
        max_seq = 0
        for raw in numbers:
            match = pattern.fullmatch((raw or "").strip())
            if match:
                max_seq = max(max_seq, int(match.group(1)))
        return f"{token}{max_seq + 1:03d}"

    @classmethod
    def _active_items(cls, plan: WorkPlan) -> list[WorkPlanItem]:
        return [item for item in plan.items if item.deleted_at is None]

    @classmethod
    def _plan_ids(cls, plan: WorkPlan) -> tuple[set[uuid.UUID], set[uuid.UUID]]:
        request_ids: set[uuid.UUID] = set()
        defect_ids: set[uuid.UUID] = set()
        for item in cls._active_items(plan):
            if item.request_id:
                request_ids.add(item.request_id)
            if item.defect_id:
                defect_ids.add(item.defect_id)
        return request_ids, defect_ids

    @classmethod
    def _busy_ids(cls, *, exclude_plan_id: uuid.UUID | None = None) -> tuple[set[uuid.UUID], set[uuid.UUID]]:
        stmt = (
            select(WorkPlanItem.request_id, WorkPlanItem.defect_id)
            .join(WorkPlan, WorkPlanItem.plan_id == WorkPlan.id)
            .where(
                WorkPlanItem.active_filter(),
                WorkPlanItem.result == ITEM_ACTIVE,
                WorkPlan.active_filter(),
                WorkPlan.status.in_((PLAN_DRAFT, PLAN_IN_PROGRESS)),
            )
        )
        if exclude_plan_id is not None:
            stmt = stmt.where(WorkPlan.id != exclude_plan_id)
        request_ids: set[uuid.UUID] = set()
        defect_ids: set[uuid.UUID] = set()
        for request_id, defect_id in db.session.execute(stmt):
            if request_id:
                request_ids.add(request_id)
            if defect_id:
                defect_ids.add(defect_id)
        return request_ids, defect_ids

    @classmethod
    def _plan_task_ids(cls, plan: WorkPlan) -> set[uuid.UUID]:
        return {item.task_id for item in cls._active_items(plan) if item.task_id}

    @classmethod
    def _busy_task_ids(cls, *, exclude_plan_id: uuid.UUID | None = None) -> set[uuid.UUID]:
        stmt = (
            select(WorkPlanItem.task_id)
            .join(WorkPlan, WorkPlanItem.plan_id == WorkPlan.id)
            .where(
                WorkPlanItem.active_filter(),
                WorkPlanItem.result == ITEM_ACTIVE,
                WorkPlanItem.task_id.is_not(None),
                WorkPlan.active_filter(),
                WorkPlan.status.in_((PLAN_DRAFT, PLAN_IN_PROGRESS)),
            )
        )
        if exclude_plan_id is not None:
            stmt = stmt.where(WorkPlan.id != exclude_plan_id)
        return {task_id for task_id in db.session.scalars(stmt) if task_id}

    @classmethod
    def _load_entity(cls, entity_type: str, entity_id: uuid.UUID):
        if entity_type == ENTITY_REQUEST:
            item = db.session.scalar(
                select(Request)
                .options(joinedload(Request.status), joinedload(Request.journal))
                .where(Request.id == entity_id, Request.active_filter())
            )
        elif entity_type == ENTITY_DEFECT:
            item = db.session.scalar(
                select(Defect)
                .options(joinedload(Defect.status), joinedload(Defect.category))
                .where(Defect.id == entity_id, Defect.active_filter())
            )
        elif entity_type == ENTITY_TASK:
            item = db.session.scalar(
                select(AssignedTask).where(AssignedTask.id == entity_id, AssignedTask.active_filter())
            )
        else:
            raise ValidationError("Укажите заявку, дефект или задачу.")
        if item is None:
            raise NotFoundError("Работа не найдена.")
        return item

    @classmethod
    def add_item(cls, plan: WorkPlan, *, entity_type: str, entity_id: uuid.UUID, user: User) -> WorkPlanItem:
        if plan.status not in {PLAN_DRAFT, PLAN_IN_PROGRESS}:
            raise ValidationError("В завершённый план нельзя добавлять работы.")
        entity = cls._load_entity(entity_type, entity_id)
        plan_requests, plan_defects = cls._plan_ids(plan)
        busy_requests, busy_defects = cls._busy_ids(exclude_plan_id=plan.id)
        plan_tasks = cls._plan_task_ids(plan)
        busy_tasks = cls._busy_task_ids(exclude_plan_id=plan.id)
        if entity_type == ENTITY_REQUEST:
            if entity_id in plan_requests:
                raise ValidationError("Эта заявка уже есть в плане.")
            if entity_id in busy_requests:
                raise ValidationError("Заявка уже входит в другой активный план.")
            if entity.status and entity.status.code not in OPEN_STATUS_CODES:
                raise ValidationError("В план можно добавить только незакрытую заявку.")
        elif entity_type == ENTITY_TASK:
            if entity_id in plan_tasks:
                raise ValidationError("Эта задача уже есть в плане.")
            if entity_id in busy_tasks:
                raise ValidationError("Задача уже входит в другой активный план.")
            from app.modules.tasks.workflow import OPEN_TASK_STATUSES

            if entity.status not in OPEN_TASK_STATUSES:
                raise ValidationError("В план можно добавить только открытую задачу.")
        else:
            if entity_id in plan_defects:
                raise ValidationError("Этот дефект уже есть в плане.")
            if entity_id in busy_defects:
                raise ValidationError("Дефект уже входит в другой активный план.")
            code = entity.status.code if entity.status else ""
            if code not in {DEFECT_OPEN, DEFECT_IN_PROGRESS}:
                raise ValidationError("В план можно добавить только открытый дефект.")
            DefectService.assert_can_add_to_plan(entity, user.id)

        sort_order = max((item.sort_order for item in cls._active_items(plan)), default=0) + 1
        description = entity.description or ""
        if entity_type == ENTITY_REQUEST:
            description = entity.description or entity.title or ""
        elif entity_type == ENTITY_TASK:
            description = entity.description or entity.title or ""
        item = WorkPlanItem(
            plan_id=plan.id,
            sort_order=sort_order,
            request_id=entity.id if entity_type == ENTITY_REQUEST else None,
            defect_id=entity.id if entity_type == ENTITY_DEFECT else None,
            task_id=entity.id if entity_type == ENTITY_TASK else None,
            result=ITEM_ACTIVE,
            number_snapshot=entity.number,
            address_snapshot=(entity.address or getattr(entity, "title", None) or ""),
            pp_snapshot=entity.pp or "",
            description_snapshot=description,
            street_snapshot=entity.street or "",
            district_snapshot=entity.district or "",
            created_by=user.id,
            updated_by=user.id,
        )
        db.session.add(item)
        db.session.flush()
        cls._log(
            plan,
            user.id,
            "add_item",
            f"В план добавлен {entity.number}",
            item_id=item.id,
            details={"entity_type": entity_type, "entity_id": str(entity.id), "number": entity.number},
        )
        plan.updated_by = user.id
        from app.modules.work_orders.blank_service import OrderBlankService

        OrderBlankService.mark_plan_stale(plan.id)
        if plan.status == PLAN_IN_PROGRESS:
            if entity_type == ENTITY_TASK:
                item.previous_status_code = entity.status
                from app.modules.tasks.services import TaskService

                TaskService.mark_in_progress_in_session(entity, user.id)
            else:
                item.previous_status_code = entity.status.code if entity.status else None
                if entity_type == ENTITY_REQUEST:
                    RequestService.mark_in_progress_in_session(entity.id, user.id)
                else:
                    DefectService.mark_in_progress_in_session(entity, user.id)
        db.session.commit()
        return item

    @classmethod
    def available_rows(cls, plan: WorkPlan, rows: list[dict]) -> list[dict]:
        """Убрать из выбора работы текущего и других активных WorkPlan."""
        plan_requests, plan_defects = cls._plan_ids(plan)
        busy_requests, busy_defects = cls._busy_ids(exclude_plan_id=plan.id)
        result = []
        for row in rows:
            entity_type = row.get("entity_type") or row.get("type")
            try:
                entity_id = uuid.UUID(str(row.get("entity_id") or row.get("id") or ""))
            except ValueError:
                continue
            if entity_type == ENTITY_REQUEST and entity_id not in plan_requests | busy_requests:
                result.append(row)
            elif entity_type == ENTITY_DEFECT and entity_id not in plan_defects | busy_defects:
                result.append(row)
            elif entity_type == ENTITY_TASK:
                plan_tasks = cls._plan_task_ids(plan)
                busy_tasks = cls._busy_task_ids(exclude_plan_id=plan.id)
                if entity_id not in plan_tasks | busy_tasks:
                    result.append(row)
        return result

    @classmethod
    def remove_draft_item(cls, plan: WorkPlan, item_id: uuid.UUID, user: User) -> None:
        if plan.status != PLAN_DRAFT:
            raise ValidationError("Из сохранённого плана работу можно только исключить с указанием причины.")
        item = next((row for row in cls._active_items(plan) if row.id == item_id), None)
        if item is None:
            raise NotFoundError("Работа не найдена в плане.")
        number = item.number_snapshot
        item.soft_delete(deleted_by=user.id)
        cls._log(plan, user.id, "remove_item", f"Удалено из черновика: {number}", item_id=item.id)
        plan.updated_by = user.id
        db.session.commit()

    @classmethod
    def save_plan(cls, plan: WorkPlan, user: User) -> WorkPlan:
        if plan.status != PLAN_DRAFT:
            raise ValidationError("Сохранить можно только черновик плана.")
        items = cls._active_items(plan)
        if not items:
            raise ValidationError("Добавьте хотя бы одну работу в план.")
        plan.number = plan.number or cls.next_number()
        plan.status = PLAN_IN_PROGRESS
        plan.saved_at = utcnow()
        plan.updated_by = user.id
        for item in items:
            if item.request_id:
                req = db.session.get(Request, item.request_id)
                if req is None:
                    raise NotFoundError("Заявка из плана не найдена.")
                item.previous_status_code = item.previous_status_code or (
                    req.status.code if req.status else "new"
                )
                RequestService.mark_in_progress_in_session(item.request_id, user.id)
                item.pp_snapshot = req.pp or item.pp_snapshot
            elif item.defect_id:
                defect = db.session.get(Defect, item.defect_id)
                if defect is None:
                    raise NotFoundError("Дефект из плана не найден.")
                previous = defect.status.code if defect.status else DEFECT_OPEN
                DefectService.mark_in_progress_in_session(defect, user.id)
                item.previous_status_code = item.previous_status_code or previous
                item.pp_snapshot = defect.pp or item.pp_snapshot
            elif item.task_id:
                task = db.session.get(AssignedTask, item.task_id)
                if task is None:
                    raise NotFoundError("Задача из плана не найдена.")
                item.previous_status_code = item.previous_status_code or task.status
                from app.modules.tasks.services import TaskService

                TaskService.mark_in_progress_in_session(task, user.id)
            item.updated_by = user.id
        cls._log(
            plan,
            user.id,
            "save",
            f"План {plan.number} сохранён, работы переведены «В работе»",
            details={"count": len(items)},
        )
        db.session.commit()
        return cls.get_owned(plan.id, user)

    @classmethod
    def _assert_can_add(cls, entity_type: str, entity_id: uuid.UUID, entity, user: User, *, skip_requests, skip_defects, skip_tasks=None) -> None:
        if entity_type == ENTITY_REQUEST:
            if entity_id in skip_requests:
                raise ValidationError("Эта заявка уже есть в плане или в другом активном плане.")
            if entity.status and entity.status.code not in OPEN_STATUS_CODES:
                raise ValidationError("В план можно добавить только незакрытую заявку.")
            return
        if entity_type == ENTITY_TASK:
            if entity_id in (skip_tasks or set()):
                raise ValidationError("Эта задача уже есть в плане или в другом активном плане.")
            from app.modules.tasks.workflow import OPEN_TASK_STATUSES

            if entity.status not in OPEN_TASK_STATUSES:
                raise ValidationError("В план можно добавить только открытую задачу.")
            return
        if entity_id in skip_defects:
            raise ValidationError("Этот дефект уже есть в плане или в другом активном плане.")
        code = entity.status.code if entity.status else ""
        if code not in {DEFECT_OPEN, DEFECT_IN_PROGRESS}:
            raise ValidationError("В план можно добавить только открытый дефект.")
        DefectService.assert_can_add_to_plan(entity, user.id)

    @classmethod
    def _build_item(cls, plan: WorkPlan, entity, entity_type: str, user: User, sort_order: int) -> WorkPlanItem:
        if entity_type == ENTITY_TASK:
            description = entity.description or entity.title or ""
            previous = entity.status
        elif entity_type == ENTITY_DEFECT:
            description = entity.description or ""
            previous = entity.status.code if entity.status else None
        else:
            description = entity.description or entity.title or ""
            previous = entity.status.code if entity.status else None
        address = entity.address or (entity.title if entity_type == ENTITY_TASK else "")
        return WorkPlanItem(
            plan_id=plan.id,
            sort_order=sort_order,
            request_id=entity.id if entity_type == ENTITY_REQUEST else None,
            defect_id=entity.id if entity_type == ENTITY_DEFECT else None,
            task_id=entity.id if entity_type == ENTITY_TASK else None,
            result=ITEM_ACTIVE,
            number_snapshot=entity.number,
            address_snapshot=address or "",
            pp_snapshot=getattr(entity, "pp", None) or "",
            description_snapshot=description,
            street_snapshot=getattr(entity, "street", None) or "",
            district_snapshot=getattr(entity, "district", None) or "",
            previous_status_code=previous,
            created_by=user.id,
            updated_by=user.id,
        )

    @classmethod
    def create_and_start(cls, user: User, raw_items: list[dict]) -> WorkPlan:
        """Создаёт план сразу «В работе». Черновик в БД не пишется."""
        parsed: list[tuple[str, uuid.UUID]] = []
        seen: set[tuple[str, uuid.UUID]] = set()
        for row in raw_items or []:
            entity_type = str(row.get("entity_type") or "").strip()
            try:
                entity_id = uuid.UUID(str(row.get("entity_id") or ""))
            except ValueError:
                continue
            if entity_type not in {ENTITY_REQUEST, ENTITY_DEFECT, ENTITY_TASK}:
                continue
            key = (entity_type, entity_id)
            if key in seen:
                continue
            seen.add(key)
            parsed.append(key)
        if not parsed:
            raise ValidationError("Добавьте хотя бы одну работу в план.")

        busy_requests, busy_defects = cls._busy_ids()
        busy_tasks = cls._busy_task_ids()
        entities = []
        for entity_type, entity_id in parsed:
            entity = cls._load_entity(entity_type, entity_id)
            cls._assert_can_add(
                entity_type,
                entity_id,
                entity,
                user,
                skip_requests=busy_requests,
                skip_defects=busy_defects,
                skip_tasks=busy_tasks,
            )
            entities.append((entity_type, entity))

        plan = WorkPlan(
            master_id=user.id,
            status=PLAN_IN_PROGRESS,
            number=cls.next_number(),
            saved_at=utcnow(),
            created_by=user.id,
            updated_by=user.id,
        )
        db.session.add(plan)
        db.session.flush()
        cls._log(plan, user.id, "create", f"Создан план работ {plan.number}")
        for index, (entity_type, entity) in enumerate(entities, start=1):
            item = cls._build_item(plan, entity, entity_type, user, index)
            db.session.add(item)
            db.session.flush()
            cls._log(
                plan,
                user.id,
                "add_item",
                f"В план добавлен {entity.number}",
                item_id=item.id,
                details={"entity_type": entity_type, "entity_id": str(entity.id), "number": entity.number},
            )
            if entity_type == ENTITY_REQUEST:
                RequestService.mark_in_progress_in_session(entity.id, user.id)
            elif entity_type == ENTITY_DEFECT:
                DefectService.mark_in_progress_in_session(entity, user.id)
            else:
                from app.modules.tasks.services import TaskService

                TaskService.mark_in_progress_in_session(entity, user.id)
        cls._log(
            plan,
            user.id,
            "save",
            f"План {plan.number} сохранён, работы переведены «В работе»",
            details={"count": len(entities)},
        )
        db.session.commit()
        return cls.get_owned(plan.id, user)

    @classmethod
    def maybe_complete_plan(cls, plan: WorkPlan, user: User) -> bool:
        items = cls._active_items(plan)
        if not items or plan.status != PLAN_IN_PROGRESS:
            return False
        if any(item.result == ITEM_ACTIVE for item in items):
            return False
        plan.status = PLAN_COMPLETED
        plan.completed_at = utcnow()
        plan.updated_by = user.id
        cls._log(plan, user.id, "complete_plan", f"План {plan.number} завершён автоматически")
        return True

    @classmethod
    def complete_item(
        cls,
        plan: WorkPlan,
        item_id: uuid.UUID,
        user: User,
        *,
        comment: str,
        files: list[FileStorage] | None = None,
    ) -> WorkPlan:
        if plan.status != PLAN_IN_PROGRESS:
            raise ValidationError("Выполнять работы можно в плане со статусом «В работе».")
        item = next((row for row in cls._active_items(plan) if row.id == item_id), None)
        if item is None:
            raise NotFoundError("Работа не найдена в плане.")
        if item.result != ITEM_ACTIVE:
            raise ValidationError("Эта работа уже закрыта в плане.")
        text = (comment or "").strip()
        if not text:
            raise ValidationError("Укажите комментарий о выполнении.")
        uploads = [storage for storage in (files or []) if storage and storage.filename]
        if item.request_id:
            req = db.session.get(Request, item.request_id)
            if req is None:
                raise NotFoundError("Заявка не найдена.")
            if uploads:
                RequestService.add_attachments(req, file_storages=uploads, user_id=user.id)
            from app.modules.work_orders.blank_service import OrderBlankService

            blank = OrderBlankService.for_plan(plan.id)
            RequestService.complete_request(
                item.request_id,
                user.id,
                comment=text,
                completion_form_number=blank.order_number if blank else None,
                commit=False,
            )
        elif item.defect_id:
            defect = db.session.get(Defect, item.defect_id)
            if defect is None:
                raise NotFoundError("Дефект не найден.")
            if uploads:
                DefectService.add_attachments(defect, uploads, user.id)
            from app.modules.work_orders.blank_service import OrderBlankService

            blank = OrderBlankService.for_plan(plan.id)
            DefectService.complete_defect(
                defect,
                user.id,
                comment=text,
                completion_form_number=blank.order_number if blank else None,
                commit=False,
            )
        elif item.task_id:
            from app.modules.tasks.services import TaskService

            task = db.session.get(AssignedTask, item.task_id)
            if task is None:
                raise NotFoundError("Задача не найдена.")
            if uploads:
                TaskService._store_files(task, uploads, user.id)
            TaskService.complete_in_session(task, user.id)
        else:
            raise ValidationError("В работе плана нет связанной заявки, дефекта или задачи.")
        now = utcnow()
        item.result = ITEM_COMPLETED
        item.complete_comment = text
        item.completed_at = now
        item.completed_by = user.id
        item.updated_by = user.id
        cls._log(plan, user.id, "complete_item", text, item_id=item.id, details={"number": item.number_snapshot})
        cls.maybe_complete_plan(plan, user)
        db.session.commit()
        return cls.get_owned(plan.id, user)

    @classmethod
    def exclude_item(
        cls,
        plan: WorkPlan,
        item_id: uuid.UUID,
        user: User,
        *,
        reason: str,
        comment: str,
        files: list[FileStorage] | None = None,
    ) -> WorkPlan:
        if plan.status != PLAN_IN_PROGRESS:
            raise ValidationError("Исключать работы можно из плана со статусом «В работе».")
        item = next((row for row in cls._active_items(plan) if row.id == item_id), None)
        if item is None:
            raise NotFoundError("Работа не найдена в плане.")
        if item.result != ITEM_ACTIVE:
            raise ValidationError("Эта работа уже закрыта в плане.")
        reason_code = (reason or "").strip()
        if reason_code not in EXCLUDE_REASON_LABELS:
            raise ValidationError("Укажите причину исключения.")
        text = (comment or "").strip()
        if not text:
            raise ValidationError("Укажите комментарий к исключению.")
        item.result = ITEM_EXCLUDED
        item.exclude_reason = reason_code
        item.exclude_comment = text
        item.excluded_at = utcnow()
        item.excluded_by = user.id
        item.updated_by = user.id
        uploads = [storage for storage in (files or []) if storage and storage.filename]
        if uploads:
            from app.core.upload_utils import UploadValidationError, save_upload

            for storage in uploads:
                try:
                    saved = save_upload(storage, relative_dir=f"work-plans/{plan.id}/exclusions/{item.id}")
                except UploadValidationError as exc:
                    raise ValidationError(str(exc)) from exc
                db.session.add(
                    Attachment(
                        uploaded_by=user.id,
                        entity_type=EntityType.WORK_PLAN_ITEM.value,
                        entity_id=item.id,
                        file_name=saved.file_name,
                        storage_key=saved.storage_key,
                        mime_type=saved.mime_type,
                        file_size=saved.file_size,
                        checksum=None,
                        created_by=user.id,
                        updated_by=user.id,
                    )
                )
        reason_label = EXCLUDE_REASON_LABELS[reason_code]
        history_text = f"Исключена из плана: {reason_label}. {text}"
        if item.request_id:
            req = RequestService._lock_request(item.request_id)
            from app.modules.waybills.services import WaybillService

            if not WaybillService.entity_in_other_active_work(
                request_id=item.request_id, skip_plan_id=plan.id
            ):
                RequestService.restore_from_plan_in_session(
                    item.request_id, user.id, item.previous_status_code
                )
            RequestService._log_history(
                req,
                user.id,
                "exclude_from_plan",
                history_text,
                {"plan_id": str(plan.id), "plan_number": plan.number, "reason": reason_code},
            )
        elif item.defect_id:
            defect = db.session.get(Defect, item.defect_id)
            if defect is not None:
                from app.modules.waybills.services import WaybillService

                if not WaybillService.entity_in_other_active_work(
                    defect_id=item.defect_id, skip_plan_id=plan.id
                ):
                    DefectService.restore_from_plan_in_session(
                        defect, user.id, item.previous_status_code
                    )
                DefectService._log_history(defect, user.id, "exclude_from_plan", history_text, {"plan_id": str(plan.id)})
        elif item.task_id:
            task = db.session.get(AssignedTask, item.task_id)
            if task is not None:
                from app.modules.tasks.services import TaskService

                TaskService.restore_in_session(task, user.id, item.previous_status_code)
        cls._log(
            plan,
            user.id,
            "exclude_item",
            history_text,
            item_id=item.id,
            details={"number": item.number_snapshot, "reason": reason_code},
        )
        cls.maybe_complete_plan(plan, user)
        db.session.commit()
        return cls.get_owned(plan.id, user)

    @classmethod
    def my_plans(cls, user: User, *, include_others: bool = False) -> list[dict]:
        filters = [WorkPlan.active_filter(), WorkPlan.status != PLAN_DRAFT]
        if not include_others:
            filters.append(WorkPlan.master_id == user.id)
        plans = list(
            db.session.scalars(
                select(WorkPlan)
                .options(
                    joinedload(WorkPlan.master),
                    selectinload(WorkPlan.items),
                )
                .where(*filters)
                .order_by(
                    case(
                        (WorkPlan.status == PLAN_DRAFT, 0),
                        (WorkPlan.status == PLAN_IN_PROGRESS, 1),
                        else_=2,
                    ),
                    WorkPlan.created_at.desc(),
                )
            ).unique()
        )
        return [cls.serialize_plan_summary(plan) for plan in plans]

    @staticmethod
    def parse_filter_date(value: str | None) -> date | None:
        try:
            return date.fromisoformat((value or "").strip())
        except ValueError:
            return None

    @classmethod
    def tracking(
        cls,
        *,
        status: str = "",
        master_id: uuid.UUID | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        work_type: str = "",
        district: str = "",
    ) -> dict:
        """Сводка WorkPlan для директорского контроля без изменения планов."""
        conditions = [WorkPlan.active_filter()]
        if status:
            conditions.append(WorkPlan.status == status)
        if master_id is not None:
            conditions.append(WorkPlan.master_id == master_id)

        local_zone = ZoneInfo("Europe/Moscow")
        if date_from is not None:
            start = datetime.combine(date_from, time.min, tzinfo=local_zone).astimezone(timezone.utc)
            conditions.append(WorkPlan.created_at >= start)
        if date_to is not None:
            finish = datetime.combine(date_to + timedelta(days=1), time.min, tzinfo=local_zone).astimezone(timezone.utc)
            conditions.append(WorkPlan.created_at < finish)

        plans = list(
            db.session.scalars(
                select(WorkPlan)
                .options(joinedload(WorkPlan.master), selectinload(WorkPlan.items))
                .where(*conditions)
                .order_by(
                    case(
                        (WorkPlan.status == PLAN_IN_PROGRESS, 0),
                        (WorkPlan.status == PLAN_DRAFT, 1),
                        else_=2,
                    ),
                    WorkPlan.created_at.desc(),
                )
            ).unique()
        )
        if work_type in {ENTITY_REQUEST, ENTITY_DEFECT} or district:
            def matches(plan: WorkPlan) -> bool:
                return any(
                    item.deleted_at is None
                    and (not work_type or item.entity_type == work_type)
                    and (not district or (item.district_snapshot or "") == district)
                    for item in plan.items
                )
            plans = [plan for plan in plans if matches(plan)]

        rows = [cls.serialize_plan_summary(plan) for plan in plans]
        master_load: dict[str, dict] = {}
        district_load: dict[str, int] = {}
        excluded_reasons: dict[str, int] = {}
        for plan, row in zip(plans, rows):
            key = str(plan.master_id)
            load = master_load.setdefault(key, {
                "name": row["master"] or "Исполнитель не указан", "plans": 0,
                "active_plans": 0, "works": 0, "remaining": 0, "done": 0,
            })
            load["plans"] += 1
            load["active_plans"] += int(plan.status in {PLAN_DRAFT, PLAN_IN_PROGRESS})
            load["works"] += row["total"]
            load["remaining"] += row["remaining"]
            load["done"] += row["done"]
            for item in cls._active_items(plan):
                if item.district_snapshot:
                    district_load[item.district_snapshot] = district_load.get(item.district_snapshot, 0) + 1
                if item.result == ITEM_EXCLUDED:
                    label = EXCLUDE_REASON_LABELS.get(item.exclude_reason or "", "Причина не указана")
                    excluded_reasons[label] = excluded_reasons.get(label, 0) + 1
        masters = list(
            db.session.scalars(
                select(User)
                .join(WorkPlan, WorkPlan.master_id == User.id)
                .where(WorkPlan.active_filter(), User.active_filter(), User.is_active.is_(True))
                .distinct()
                .order_by(User.full_name)
            ).unique()
        )
        return {
            "plans": rows,
            "masters": masters,
            "districts": sorted(district_load),
            "master_load": sorted(master_load.values(), key=lambda item: (-item["remaining"], item["name"])),
            "district_load": sorted(
                ({"name": name, "count": count} for name, count in district_load.items()),
                key=lambda item: (-item["count"], item["name"]),
            ),
            "excluded_reasons": sorted(
                ({"name": name, "count": count} for name, count in excluded_reasons.items()),
                key=lambda item: (-item["count"], item["name"]),
            ),
            "stats": {
                "total": len(rows),
                "draft": sum(1 for row in rows if row["status"] == PLAN_DRAFT),
                "in_progress": sum(1 for row in rows if row["status"] == PLAN_IN_PROGRESS),
                "completed": sum(1 for row in rows if row["status"] == PLAN_COMPLETED),
                "works": sum(row["total"] for row in rows),
                "done": sum(row["done"] for row in rows),
                "remaining": sum(row["remaining"] for row in rows),
            },
        }

    @classmethod
    def active_assignments(cls, entity_type: str, entity_id: uuid.UUID) -> list[dict]:
        """Планы, в которых работа действительно находится у мастера сейчас."""
        column = WorkPlanItem.request_id if entity_type == ENTITY_REQUEST else WorkPlanItem.defect_id
        rows = list(db.session.scalars(
            select(WorkPlanItem)
            .join(WorkPlan, WorkPlan.id == WorkPlanItem.plan_id)
            .options(joinedload(WorkPlanItem.plan).joinedload(WorkPlan.master))
            .where(
                WorkPlanItem.active_filter(),
                column == entity_id,
                WorkPlanItem.result == ITEM_ACTIVE,
                WorkPlan.active_filter(),
                WorkPlan.status.in_((PLAN_DRAFT, PLAN_IN_PROGRESS)),
            )
            .order_by(WorkPlan.created_at.desc())
        ).unique())
        return [
            {
                "master": item.plan.master.full_name if item.plan and item.plan.master else "Исполнитель не указан",
                "number": item.plan.number or "—",
                "date": cls._fmt_date(item.plan.created_at),
                "status": PLAN_STATUS_LABELS.get(item.plan.status, item.plan.status),
                "url": url_for("work_orders.plan_page", plan_id=item.plan_id),
            }
            for item in rows
        ]

    @classmethod
    def serialize_plan_summary(cls, plan: WorkPlan) -> dict:
        items = cls._active_items(plan)
        done = sum(1 for item in items if item.result == ITEM_COMPLETED)
        excluded = sum(1 for item in items if item.result == ITEM_EXCLUDED)
        return {
            "id": str(plan.id),
            "number": plan.number or "—",
            "status": plan.status,
            "status_label": PLAN_STATUS_LABELS.get(plan.status, plan.status),
            "created_at": cls._fmt_dt(plan.created_at),
            "created_date": cls._fmt_date(plan.created_at),
            "saved_at": cls._fmt_dt(plan.saved_at),
            "completed_at": cls._fmt_dt(plan.completed_at),
            "master": plan.master.full_name if plan.master else "",
            "master_id": str(plan.master_id),
            "total": len(items),
            "done": done,
            "excluded": excluded,
            "active": sum(1 for item in items if item.result == ITEM_ACTIVE),
            "remaining": sum(1 for item in items if item.result == ITEM_ACTIVE),
            "progress_percent": int(round((done + excluded) * 100 / len(items))) if items else 0,
            "editable": False,
        }

    @classmethod
    def serialize_plan(cls, plan: WorkPlan, user: User | None = None) -> dict:
        items = cls._active_items(plan)
        items.sort(key=lambda row: row.sort_order)
        summary = cls.serialize_plan_summary(plan)
        history = []
        for entry in sorted(plan.history or [], key=lambda row: row.created_at or row.id, reverse=True):
            if entry.deleted_at is not None:
                continue
            history.append(
                {
                    "id": str(entry.id),
                    "action": entry.action,
                    "comment": entry.comment or "",
                    "user": entry.changed_by_user.full_name if entry.changed_by_user else "",
                    "created_at": cls._fmt_dt(entry.created_at),
                }
            )
        from app.modules.work_orders.blank_service import OrderBlankService

        summary.update(
            {
                "items": [cls.serialize_item(item, plan_status=plan.status) for item in items],
                "history": history,
                "readonly": plan.status == PLAN_COMPLETED,
                "order": OrderBlankService.summary(OrderBlankService.for_plan(plan.id)),
            }
        )
        return summary

    @classmethod
    def serialize_item(cls, item: WorkPlanItem, user: User | None = None, *, plan_status: str | None = None) -> dict:
        entity = item.request if item.request_id else item.defect if item.defect_id else item.task
        live_status = ""
        live_status_code = ""
        pp = item.pp_snapshot or ""
        address = item.address_snapshot or ""
        description = item.description_snapshot or ""
        number = item.number_snapshot
        if entity is not None:
            number = getattr(entity, "number", None) or number
            address = getattr(entity, "address", None) or address
            pp = (getattr(entity, "pp", None) or pp)
            if item.request_id or item.task_id:
                description = getattr(entity, "description", None) or getattr(entity, "title", None) or description
            else:
                description = getattr(entity, "description", None) or description
            status = getattr(entity, "status", None)
            if item.task_id and isinstance(status, str):
                from app.modules.tasks.workflow import STATUS_LABELS

                live_status = STATUS_LABELS.get(status, status)
                live_status_code = status
            elif status is not None and not isinstance(status, str):
                live_status = status.name
                live_status_code = status.code
        latitude = getattr(entity, "latitude", None) if entity is not None else None
        longitude = getattr(entity, "longitude", None) if entity is not None else None
        photos = cls._entity_photos(item)
        return {
            "id": str(item.id),
            "entity_type": item.entity_type,
            "entity_id": str(item.request_id or item.defect_id or item.task_id),
            "type_label": TYPE_LABELS.get(item.entity_type, "Работа"),
            "number": number,
            "address": address,
            "pp": pp,
            "description": description,
            "street": item.street_snapshot or (entity.street if entity is not None else "") or "",
            "district": item.district_snapshot or (entity.district if entity is not None else "") or "",
            # Единый контракт frontend-карт: оставляем короткие lat/lng.
            "lat": float(latitude) if latitude is not None else None,
            "lng": float(longitude) if longitude is not None else None,
            "result": item.result,
            "result_label": ITEM_RESULT_LABELS.get(item.result, item.result),
            "status": live_status,
            "status_code": live_status_code,
            "complete_comment": item.complete_comment or "",
            "completed_at": cls._fmt_dt(item.completed_at),
            "completed_by": item.completed_by_user.full_name if item.completed_by_user else "",
            "exclude_reason": item.exclude_reason or "",
            "exclude_reason_label": EXCLUDE_REASON_LABELS.get(item.exclude_reason or "", ""),
            "exclude_comment": item.exclude_comment or "",
            "excluded_at": cls._fmt_dt(item.excluded_at),
            "excluded_by": item.excluded_by_user.full_name if item.excluded_by_user else "",
            "exclusion_files": cls._exclusion_files(item),
            "photos": photos,
            "url": cls._entity_url(item),
            "can_complete": (
                item.result == ITEM_ACTIVE
                and (plan_status or (item.plan.status if item.plan else "")) == PLAN_IN_PROGRESS
                and not cls._defect_locked(item, entity, user)
            ),
            "can_exclude": (
                item.result == ITEM_ACTIVE
                and (plan_status or (item.plan.status if item.plan else "")) == PLAN_IN_PROGRESS
                and not cls._defect_locked(item, entity, user)
            ),
        }

    @staticmethod
    def _entity_url(item: WorkPlanItem) -> str:
        if item.defect_id:
            return url_for("defects.detail", defect_id=item.defect_id)
        if item.task_id:
            return url_for("tasks.detail", task_id=item.task_id)
        if item.request_id:
            return url_for("requests.detail", request_id=item.request_id)
        return ""

    @staticmethod
    def _defect_locked(item: WorkPlanItem, entity, user: User | None) -> bool:
        executor_id = getattr(entity, "executor_id", None) if item.defect_id else None
        return bool(executor_id and user is not None and executor_id != user.id)

    @classmethod
    def _exclusion_files(cls, item: WorkPlanItem) -> list[dict]:
        files = db.session.scalars(
            select(Attachment)
            .options(joinedload(Attachment.uploader))
            .where(
                Attachment.entity_type == EntityType.WORK_PLAN_ITEM.value,
                Attachment.entity_id == item.id,
                Attachment.active_filter(),
            )
            .order_by(Attachment.created_at.asc())
        )
        return [
            {
                "id": str(file.id),
                "name": file.file_name,
                "author": file.uploader.full_name if file.uploader else "",
                "url": url_for("work_orders.download_exclusion_attachment", item_id=item.id, attachment_id=file.id, inline=1),
            }
            for file in files
        ]

    @classmethod
    def _entity_photos(cls, item: WorkPlanItem) -> list[dict]:
        if item.task_id:
            entity_type = EntityType.ASSIGNED_TASK.value
            entity_id = item.task_id
        elif item.request_id:
            entity_type = EntityType.REQUEST.value
            entity_id = item.request_id
        else:
            entity_type = EntityType.DEFECT.value
            entity_id = item.defect_id
        if entity_id is None:
            return []
        files = list(
            db.session.scalars(
                select(Attachment)
                .options(joinedload(Attachment.uploader))
                .where(
                    Attachment.entity_type == entity_type,
                    Attachment.entity_id == entity_id,
                    Attachment.active_filter(),
                    Attachment.mime_type.ilike("image/%"),
                )
                .order_by(Attachment.created_at.desc())
            )
        )
        photos = []
        for file in files:
            if item.request_id:
                preview = url_for(
                    "requests.download_attachment",
                    request_id=item.request_id,
                    attachment_id=file.id,
                    inline=1,
                )
            elif item.task_id:
                preview = url_for(
                    "tasks.download",
                    task_id=item.task_id,
                    attachment_id=file.id,
                    inline=1,
                )
            else:
                preview = url_for(
                    "defects.download_attachment",
                    defect_id=item.defect_id,
                    attachment_id=file.id,
                    inline=1,
                )
            photos.append(
                {
                    "id": str(file.id),
                    "name": file.file_name,
                    "author": file.uploader.full_name if file.uploader else "",
                    "preview_url": preview,
                }
            )
        return photos

    @classmethod
    def related_works(
        cls,
        *,
        entity_type: str,
        entity_id: uuid.UUID,
        plan: WorkPlan | None,
        extra_skip_requests: set[uuid.UUID] | None = None,
        extra_skip_defects: set[uuid.UUID] | None = None,
        user: User | None = None,
    ) -> dict:
        if entity_type == ENTITY_TASK:
            return {"pp": "", "by_pp": [], "by_address": [], "by_district": []}
        source = cls._load_entity(entity_type, entity_id)
        plan_requests, plan_defects = cls._plan_ids(plan) if plan is not None else (set(), set())
        if entity_type == ENTITY_REQUEST:
            plan_requests.add(entity_id)
        else:
            plan_defects.add(entity_id)
        busy_requests, busy_defects = cls._busy_ids(exclude_plan_id=plan.id if plan else None)
        skip_requests = plan_requests | busy_requests | set(extra_skip_requests or ())
        skip_defects = plan_defects | busy_defects | set(extra_skip_defects or ())
        pp_key = normalize_pp(getattr(source, "pp", None))
        street_key = (source.street or "").strip().casefold()
        address_key = (source.address or "").strip().casefold()
        district_key = (source.district or "").strip().casefold()

        by_pp: list[dict] = []
        by_address: list[dict] = []
        by_district: list[dict] = []
        seen_requests: set[uuid.UUID] = set(skip_requests)
        seen_defects: set[uuid.UUID] = set(skip_defects)

        def take(bucket: list[dict], kind: str, rows, predicate) -> None:
            for row in rows:
                if kind == ENTITY_REQUEST:
                    if row.id in seen_requests or not predicate(row):
                        continue
                    seen_requests.add(row.id)
                else:
                    if row.id in seen_defects or not predicate(row):
                        continue
                    seen_defects.add(row.id)
                bucket.append(cls._related_dict(kind, row, user))
                if len(bucket) >= RELATED_LIMIT:
                    break

        open_requests = cls._open_requests()
        open_defects = cls._open_defects()
        if pp_key:
            take(by_pp, ENTITY_REQUEST, open_requests, lambda row: normalize_pp(row.pp) == pp_key)
            take(by_pp, ENTITY_DEFECT, open_defects, lambda row: normalize_pp(row.pp) == pp_key)
        take(
            by_address,
            ENTITY_REQUEST,
            open_requests,
            lambda row: bool(street_key and (row.street or "").strip().casefold() == street_key)
            or bool(address_key and (row.address or "").strip().casefold() == address_key),
        )
        take(
            by_address,
            ENTITY_DEFECT,
            open_defects,
            lambda row: bool(street_key and (row.street or "").strip().casefold() == street_key)
            or bool(address_key and (row.address or "").strip().casefold() == address_key),
        )
        if district_key:
            take(
                by_district,
                ENTITY_REQUEST,
                open_requests,
                lambda row: (row.district or "").strip().casefold() == district_key,
            )
            take(
                by_district,
                ENTITY_DEFECT,
                open_defects,
                lambda row: (row.district or "").strip().casefold() == district_key,
            )
        pp_label = (source.pp or "").strip() or pp_key
        return {
            "pp": pp_label,
            "pp_key": pp_key,
            "address": source.address or "",
            "street": source.street or "",
            "district": source.district or "",
            "by_pp": by_pp,
            "by_address": by_address,
            "by_district": by_district,
        }

    @classmethod
    def _open_requests(cls) -> list[Request]:
        return list(
            db.session.scalars(
                select(Request)
                .options(joinedload(Request.status), joinedload(Request.journal))
                .join(RequestStatus, Request.status_id == RequestStatus.id)
                .where(Request.active_filter(), RequestStatus.code.in_(tuple(OPEN_STATUS_CODES)))
                .order_by(Request.received_at.desc().nullslast(), Request.created_at.desc())
                .limit(400)
            ).unique()
        )

    @classmethod
    def _open_defects(cls) -> list[Defect]:
        return list(
            db.session.scalars(
                select(Defect)
                .options(joinedload(Defect.status))
                .join(DefectStatus, Defect.status_id == DefectStatus.id)
                .where(Defect.active_filter(), DefectStatus.code.in_((DEFECT_OPEN, DEFECT_IN_PROGRESS)))
                .order_by(Defect.created_at.desc())
                .limit(400)
            ).unique()
        )

    @staticmethod
    def _related_dict(entity_type: str, item, user: User | None = None) -> dict:
        executor_id = getattr(item, "executor_id", None)
        can_add = entity_type != ENTITY_DEFECT or executor_id is None or (user is not None and executor_id == user.id)
        return {
            "id": str(item.id),
            "entity_type": entity_type,
            "entity_id": str(item.id),
            "type_label": "Заявка" if entity_type == ENTITY_REQUEST else "Дефект",
            "number": item.number,
            "address": item.address or "",
            "pp": item.pp or "",
            "description": (item.description or (item.title if entity_type == ENTITY_REQUEST else "") or "")[:180],
            "status": item.status.name if item.status else "",
            "status_code": item.status.code if item.status else "",
            "can_add_to_plan": can_add,
        }
