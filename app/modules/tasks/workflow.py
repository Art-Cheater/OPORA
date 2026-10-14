"""Статусы и подписи задач."""

STATUS_ASSIGNED = "assigned"
STATUS_IN_PROGRESS = "in_progress"
STATUS_DONE = "done"
STATUS_CANCELLED = "cancelled"

OPEN_TASK_STATUSES = (STATUS_ASSIGNED, STATUS_IN_PROGRESS)

STATUS_LABELS = {
    STATUS_ASSIGNED: "Поставлена",
    STATUS_IN_PROGRESS: "В работе",
    STATUS_DONE: "Выполнена",
    STATUS_CANCELLED: "Отменена",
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

EXECUTOR_ROLE_CODES = ("master", "telemecanic")
EXECUTOR_POSITION_CODES = ("master", "telemecanic")
