"""Blueprint модуля auth."""

from flask import Blueprint

auth_bp = Blueprint(
    "auth",
    __name__,
    url_prefix="/auth",
    template_folder="templates",
)

from app.modules.auth import routes  # noqa: E402, F401
from app.modules.auth import passkey_routes  # noqa: E402, F401
