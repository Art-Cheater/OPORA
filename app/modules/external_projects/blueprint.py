"""Blueprint проектов сторонних организаций."""

from flask import Blueprint

external_projects_bp = Blueprint(
    "external_projects",
    __name__,
    url_prefix="/external-projects",
    template_folder="templates",
)

from app.modules.external_projects import routes  # noqa: E402, F401
