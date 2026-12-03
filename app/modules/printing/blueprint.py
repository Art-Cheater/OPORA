"""Blueprint Print Hub: интерфейс «Печать» и API локального шлюза печати."""

from flask import Blueprint

from app.extensions import csrf

print_bp = Blueprint(
    "printing",
    __name__,
    url_prefix="/print",
    template_folder="templates",
)

# API шлюза: аутентификация по токену устройства в заголовке, без cookie-сессии,
# поэтому CSRF-токен формы к нему не применим.
print_gateway_api_bp = Blueprint("print_gateway_api", __name__, url_prefix="/print/gateway/api")
csrf.exempt(print_gateway_api_bp)

from app.modules.printing import gateway_routes, routes  # noqa: E402, F401
