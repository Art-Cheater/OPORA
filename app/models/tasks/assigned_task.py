"""Задача директора или задача, порождённая дефектом."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import DateTime, ForeignKey, Index, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import BaseModel
from app.models.types import GUID

if TYPE_CHECKING:
    from app.models.auth.user import User
    from app.models.defects.defect import Defect


class AssignedTask(BaseModel):
    """Поручение сотруднику со сроком, файлами и связями с другими сущностями."""

    __tablename__ = "assigned_tasks"
    __table_args__ = (
        Index("ix_assigned_tasks_number", "number", unique=True),
        Index("ix_assigned_tasks_assignee_id", "assignee_id"),
        Index("ix_assigned_tasks_author_id", "author_id"),
        Index("ix_assigned_tasks_status", "status"),
        Index("ix_assigned_tasks_due_at", "due_at"),
        Index("ix_assigned_tasks_deleted_created", "deleted_at", "created_at"),
        Index(
            "uq_assigned_tasks_defect",
            "defect_id",
            unique=True,
            postgresql_where=text("deleted_at IS NULL AND defect_id IS NOT NULL"),
            sqlite_where=text("deleted_at IS NULL AND defect_id IS NOT NULL"),
        ),
    )

    number: Mapped[str] = mapped_column(String(50), nullable=False)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    assignee_id: Mapped[uuid.UUID] = mapped_column(
        GUID(),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    author_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="assigned")
    source: Mapped[str] = mapped_column(String(20), nullable=False, default="director")
    priority: Mapped[str] = mapped_column(String(20), nullable=False, default="normal")
    address: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    street: Mapped[str | None] = mapped_column(String(500), nullable=True)
    district: Mapped[str | None] = mapped_column(String(255), nullable=True)
    pp: Mapped[str | None] = mapped_column(String(255), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    viewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completion_note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    defect_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(),
        ForeignKey("defects.id", ondelete="SET NULL"),
        nullable=True,
    )

    assignee: Mapped[User] = relationship("User", foreign_keys=[assignee_id])
    author: Mapped[User | None] = relationship("User", foreign_keys=[author_id])
    defect: Mapped[Defect | None] = relationship("Defect", foreign_keys=[defect_id])
    links: Mapped[list[AssignedTaskLink]] = relationship(
        "AssignedTaskLink",
        back_populates="task",
        foreign_keys="AssignedTaskLink.task_id",
        order_by="AssignedTaskLink.created_at.asc()",
    )

    def __repr__(self) -> str:
        return f"<AssignedTask {self.number}>"


class AssignedTaskLink(BaseModel):
    """Ссылка задачи на заявку, письмо, проект, объект или другую сущность."""

    __tablename__ = "assigned_task_links"
    __table_args__ = (
        Index("ix_assigned_task_links_task_id", "task_id"),
        Index("ix_assigned_task_links_entity", "entity_type", "entity_id"),
        Index(
            "uq_assigned_task_links_entity",
            "task_id",
            "entity_type",
            "entity_id",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
            sqlite_where=text("deleted_at IS NULL"),
        ),
    )

    task_id: Mapped[uuid.UUID] = mapped_column(
        GUID(),
        ForeignKey("assigned_tasks.id", ondelete="CASCADE"),
        nullable=False,
    )
    entity_type: Mapped[str] = mapped_column(String(40), nullable=False)
    entity_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    label: Mapped[str] = mapped_column(String(500), nullable=False, default="")

    task: Mapped[AssignedTask] = relationship(
        "AssignedTask",
        back_populates="links",
        foreign_keys=[task_id],
    )

    def __repr__(self) -> str:
        return f"<AssignedTaskLink {self.entity_type} {self.entity_id}>"
