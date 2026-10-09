"""Выборки проектов сторонних организаций."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import exists, or_, select
from sqlalchemy.orm import selectinload

from app.core.search import like_or, like_patterns

from app.extensions import db
from app.models.auth.user import User
from app.models.contractors.contractor import Contractor
from app.models.enums import EntityType
from app.models.external_projects.project import ExternalProject, ExternalProjectApprover
from app.models.files.attachment import Attachment


@dataclass
class ExternalProjectFilter:
    q: str = ""


class ExternalProjectRepository:
    @staticmethod
    def get(project_id: uuid.UUID) -> ExternalProject | None:
        return db.session.scalar(
            select(ExternalProject)
            .options(
                selectinload(ExternalProject.contractor),
                selectinload(ExternalProject.approvers).selectinload(ExternalProjectApprover.user),
            )
            .where(ExternalProject.id == project_id, ExternalProject.active_filter())
        )

    @staticmethod
    def list_contractors() -> list[Contractor]:
        return list(
            db.session.scalars(
                select(Contractor)
                .where(Contractor.active_filter(), Contractor.is_active.is_(True))
                .order_by(Contractor.name.asc())
            )
        )

    @classmethod
    def paginated_list(cls, filters: ExternalProjectFilter, page: int = 1, per_page: int = 20):
        stmt = (
            select(ExternalProject)
            .options(
                selectinload(ExternalProject.contractor),
                selectinload(ExternalProject.approvers).selectinload(ExternalProjectApprover.user),
            )
            .where(ExternalProject.active_filter())
        )
        q = (filters.q or "").strip()
        if q:
            patterns = like_patterns(q)
            approver_match = exists(
                select(ExternalProjectApprover.id)
                .join(User, User.id == ExternalProjectApprover.user_id)
                .where(
                    ExternalProjectApprover.project_id == ExternalProject.id,
                    ExternalProjectApprover.active_filter(),
                    like_or(User.full_name, patterns=patterns),
                )
            )
            contractor_match = exists(
                select(Contractor.id).where(
                    Contractor.id == ExternalProject.contractor_id,
                    like_or(Contractor.name, patterns=patterns),
                )
            )
            stmt = stmt.where(
                or_(
                    like_or(
                        ExternalProject.name,
                        ExternalProject.organization_name,
                        ExternalProject.work_type,
                        patterns=patterns,
                    ),
                    contractor_match,
                    approver_match,
                )
            )
        stmt = stmt.order_by(ExternalProject.updated_at.desc(), ExternalProject.created_at.desc())
        return db.paginate(stmt, page=page, per_page=per_page, error_out=False)

    @staticmethod
    def list_files(project_id: uuid.UUID) -> list[Attachment]:
        return list(
            db.session.scalars(
                select(Attachment)
                .where(
                    Attachment.entity_type == EntityType.EXTERNAL_PROJECT.value,
                    Attachment.entity_id == project_id,
                    Attachment.active_filter(),
                )
                .order_by(Attachment.created_at.asc())
            )
        )

    @staticmethod
    def active_approvers(project_id: uuid.UUID) -> list[ExternalProjectApprover]:
        return list(
            db.session.scalars(
                select(ExternalProjectApprover)
                .options(selectinload(ExternalProjectApprover.user))
                .where(
                    ExternalProjectApprover.project_id == project_id,
                    ExternalProjectApprover.active_filter(),
                )
            )
        )
