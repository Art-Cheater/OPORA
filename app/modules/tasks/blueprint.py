"""Blueprint раздела задач."""

from flask import Blueprint

tasks_bp = Blueprint(
    "tasks",
    __name__,
    url_prefix="/tasks",
    template_folder="templates",
)

from app.modules.tasks import routes  # noqa: E402, F401
