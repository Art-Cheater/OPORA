"""Карточка проекта сторонней организации и комментарии согласующих."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import DateTime, ForeignKey, Index, Text, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import BaseModel
from app.models.types import GUID

if TYPE_CHECKING:
    from app.models.auth.user import User
    from app.models.contractors.contractor import Contractor


class ExternalProject(BaseModel):
    """Проект, который ведёт сторонняя организация."""

    __tablename__ = "external_projects"
    __table_args__ = (
        Index("ix_external_projects_name", "name"),
        Index("ix_external_projects_contractor_id", "contractor_id"),
        Index("ix_external_projects_deleted_created", "deleted_at", "created_at"),
    )

    name: Mapped[str] = mapped_column(Text, nullable=False)
    organization_name: Mapped[str] = mapped_column(Text, nullable=False)
    work_type: Mapped[str] = mapped_column(Text, nullable=False)
    contractor_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(),
        ForeignKey("contractors.id", ondelete="SET NULL"),
        nullable=True,
    )

    contractor: Mapped[Contractor | None] = relationship(
        "Contractor",
        foreign_keys=[contractor_id],
    )
    approvers: Mapped[list[ExternalProjectApprover]] = relationship(
        "ExternalProjectApprover",
        back_populates="project",
        foreign_keys="ExternalProjectApprover.project_id",
    )

    def __repr__(self) -> str:
        return f"<ExternalProject {self.name[:40]}>"


class ExternalProjectApprover(BaseModel):
    """Назначенное согласующее лицо и его отдельный комментарий."""

    __tablename__ = "external_project_approvers"
    __table_args__ = (
        Index("ix_external_project_approvers_project_id", "project_id"),
        Index("ix_external_project_approvers_user_id", "user_id"),
        Index(
            "uq_external_project_approvers_active",
            "project_id",
            "user_id",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
            sqlite_where=text("deleted_at IS NULL"),
        ),
    )

    project_id: Mapped[uuid.UUID] = mapped_column(
        GUID(),
        ForeignKey("external_projects.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        GUID(),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    commented_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    project: Mapped[ExternalProject] = relationship(
        "ExternalProject",
        back_populates="approvers",
        foreign_keys=[project_id],
    )
    user: Mapped[User | None] = relationship("User", foreign_keys=[user_id])

    def __repr__(self) -> str:
        return f"<ExternalProjectApprover {self.user_id}>"
