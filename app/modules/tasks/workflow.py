"""Статусы и подписи задач."""

STATUS_ASSIGNED = "assigned"
STATUS_VIEWED = "viewed"
STATUS_IN_PROGRESS = "in_progress"
STATUS_DONE = "done"
STATUS_CANCELLED = "cancelled"

OPEN_TASK_STATUSES = (STATUS_ASSIGNED, STATUS_VIEWED, STATUS_IN_PROGRESS)

STATUS_LABELS = {
    STATUS_ASSIGNED: "Отправлена",
    STATUS_VIEWED: "Просмотрено",
    STATUS_IN_PROGRESS: "В работе",
    STATUS_DONE: "Выполнена",
    STATUS_CANCELLED: "Отменена",
}

# Доля прохождения: отправлена — 0, открыл — 33, взял — 66, закрыл — 100.
STATUS_PROGRESS = {
    STATUS_ASSIGNED: 0,
    STATUS_VIEWED: 33,
    STATUS_IN_PROGRESS: 66,
    STATUS_DONE: 100,
    STATUS_CANCELLED: 0,
}

SOURCE_DIRECTOR = "director"
SOURCE_DEFECT = "defect"

SOURCE_LABELS = {
    SOURCE_DIRECTOR: "Постановка директора",
    SOURCE_DEFECT: "Дефект",
}

PRIORITY_NORMAL = "normal"
PRIORITY_URGENT = "urgent"

PRIORITY_LABELS = {
    PRIORITY_NORMAL: "Обычная",
    PRIORITY_URGENT: "Срочная",
}

EXECUTOR_ROLE_CODES = ("master",)
EXECUTOR_POSITION_CODES = ("master",)
