"""Навигация в стиле Apple: группы меню, быстрый доступ, bento, нижняя панель."""

from __future__ import annotations

import re

SIDEBAR_TOURS = {
    "sidebar", "logo", "dashboard", "requests", "work-orders", "objects", "projects",
    "external-projects", "tenders", "contracts", "contractors", "agreements", "inquiries",
    "eis", "reports", "messenger", "documents", "employees", "roles", "fields",
    "positions", "wallpapers", "about", "audit", "login-logs", "user-card",
}


def _sidebar(html: str) -> str:
    start = html.index('<aside class="sidebar"')
    return html[start : html.index("</aside>", start)]


PLACES = ("today", "requests", "pto", "monitoring", "messages", "documents", "print", "reports", "settings")
TOP_PLACES = ("today", "requests", "pto", "monitoring", "messages", "documents", "print", "reports")


def _group(sidebar: str, key: str) -> str | None:
    m = re.search(rf'<div class="sidebar__group[^"]*" data-place="{key}">.*?<!--/group-->', sidebar, re.S)
    return m.group(0) if m else None


def _topnav(html: str) -> str:
    start = html.index('<nav class="places-nav')
    return html[start : html.index("</nav>", start)]


def _pill(nav: str, key: str) -> str | None:
    m = re.search(rf'<a [^>]*data-place-nav="{key}"[^>]*>', nav)
    return m.group(0) if m else None


def test_top_nav_has_places_as_pills(admin_client):
    nav = _topnav(admin_client.get("/").get_data(as_text=True))
    for key in TOP_PLACES:
        assert _pill(nav, key), key
    assert _pill(nav, "settings") is None
    assert 'href="/projects/"' in _pill(nav, "pto")
    assert ">ПТО<" in nav and ">Мониторинг<" in nav
    assert "is-active" in _pill(nav, "today")


def test_top_nav_marks_current_place(admin_client):
    nav = _topnav(admin_client.get("/contracts/").get_data(as_text=True))
    assert "is-active" in _pill(nav, "pto")
    assert "is-active" not in _pill(nav, "monitoring")


def test_rail_groups_cover_all_places(admin_client):
    sidebar = _sidebar(admin_client.get("/contracts/").get_data(as_text=True))
    for key in PLACES:
        assert _group(sidebar, key), key
    pto = _group(sidebar, "pto")
    for href in ("/projects/", "/tenders/", "/objects/", "/contracts/", "/agreements/", "/contractors/", "/eis/"):
        assert f'href="{href}"' in pto, href
    assert "is-current" in pto.split(">", 1)[0]
    monitoring = _group(sidebar, "monitoring")
    assert "is-current" not in monitoring.split(">", 1)[0]
    for href in ("/devices/", "/irz", "/tasks/", "/tracking/"):
        assert re.search(rf'href="[^"]*{re.escape(href)}', monitoring), href


def test_rail_holds_theme_toggle_and_tour(admin_client):
    sidebar = _sidebar(admin_client.get("/").get_data(as_text=True))
    assert "data-theme-toggle" in sidebar
    assert 'id="oporaTourBtn"' in sidebar


def test_place_tabs_show_sections_of_current_place(admin_client):
    html = admin_client.get("/contracts/").get_data(as_text=True)
    start = html.index('<nav class="place-tabs')
    tabs = html[start : html.index("</nav>", start)]
    for href in ("/projects/", "/tenders/", "/contracts/", "/contractors/"):
        assert f'href="{href}"' in tabs, href
    assert re.search(r'href="/contracts/"[^>]*is-active|is-active[^>]*href="/contracts/"', tabs)


def test_no_place_tabs_on_dashboard(admin_client):
    assert "place-tabs" not in admin_client.get("/").get_data(as_text=True)


def test_places_respect_permissions(client, app):
    _login_with_permissions(app, client, "places-viewer@test.local", ["requests.view"])
    html = client.get("/requests/").get_data(as_text=True)
    sidebar, nav = _sidebar(html), _topnav(html)
    assert _group(sidebar, "requests") and _pill(nav, "requests")
    assert _group(sidebar, "pto") is None and _pill(nav, "pto") is None
    assert _group(sidebar, "monitoring") is None and _pill(nav, "monitoring") is None
    assert "place-tabs" not in html


def test_sidebar_keeps_tour_anchors(admin_client):
    sidebar = _sidebar(admin_client.get("/").get_data(as_text=True))
    tours = set(re.findall(r'data-tour="([^"]+)"', sidebar))
    missing = {t for t in SIDEBAR_TOURS if t not in tours}
    # external-projects виден не всем; остальные у админа обязаны остаться
    assert missing <= {"external-projects"}, missing
    assert 'id="messengerUnreadBadge"' in sidebar


def _login_with_permissions(app, client, email, codes):
    from app.extensions import db
    from app.models.auth.associations import RolePermission
    from app.models.auth.permission import Permission
    from app.models.auth.role import Role
    from app.modules.auth.services import AuthService

    with app.app_context():
        role = Role(code=f"qa_{email.split('@')[0].replace('-', '_')}", name=email, description="QA")
        db.session.add(role)
        db.session.flush()
        for code in codes:
            permission = db.session.scalar(db.select(Permission).where(Permission.code == code))
            db.session.add(RolePermission(role_id=role.id, permission_id=permission.id))
        db.session.commit()
        AuthService.create_user(email, "pass12345", email, role.code)
    client.post("/auth/login", data={"email": email, "password": "pass12345"})


def _create_menu(html: str) -> str:
    start = html.index("data-quick-create")
    return html[start : html.index("</ul>", start)]


def test_topbar_create_menu_for_admin(admin_client):
    menu = _create_menu(admin_client.get("/").get_data(as_text=True))
    for href in ("/requests/new", "/projects/new", "/contracts/new"):
        assert f'href="{href}"' in menu, href


def test_topbar_create_menu_hidden_without_rights(client, app):
    _login_with_permissions(app, client, "viewer-only@test.local", ["requests.view"])
    html = client.get("/requests/").get_data(as_text=True)
    assert "data-quick-create" not in html


def test_topbar_create_menu_lists_only_allowed_items(client, app):
    _login_with_permissions(app, client, "dispatcher-qa@test.local", ["requests.view", "requests.create"])
    menu = _create_menu(client.get("/requests/").get_data(as_text=True))
    assert 'href="/requests/new"' in menu
    assert "/projects/new" not in menu and "/contracts/new" not in menu


DASHBOARD_TOURS = (
    "dashboard-hero", "dashboard-metrics", "dashboard-attention",
    "dashboard-requests", "dashboard-projects", "dashboard-contracts", "dashboard-actions",
)


def test_dashboard_uses_bento_grid(admin_client):
    html = admin_client.get("/").get_data(as_text=True)
    assert 'class="dash-bento"' in html
    for tour in DASHBOARD_TOURS:
        assert f'data-tour="{tour}"' in html, tour
    assert 'id="dashClock"' in html


def test_dashboard_quick_actions_come_before_recent_requests(admin_client):
    html = admin_client.get("/").get_data(as_text=True)
    assert html.index('data-tour="dashboard-actions"') < html.index('data-tour="dashboard-attention"')
    assert html.index('data-tour="dashboard-actions"') < html.index('data-tour="dashboard-requests"')


def _tabbar(html: str) -> str:
    start = html.index('<nav class="tabbar')
    return html[start : html.index("</nav>", start)]


def test_mobile_tabbar_links(admin_client):
    html = admin_client.get("/").get_data(as_text=True)
    bar = _tabbar(html)
    for href in ('href="/"', 'href="/requests/"', 'href="/requests/new"', 'href="/objects/"'):
        assert href in bar, href
    assert "data-tabbar-menu" in bar
    assert "js/tabbar.js" in html


def test_mobile_tabbar_respects_permissions(client, app):
    _login_with_permissions(app, client, "tabbar-viewer@test.local", ["requests.view"])
    bar = _tabbar(client.get("/requests/").get_data(as_text=True))
    assert 'href="/requests/"' in bar
    assert "/requests/new" not in bar
    assert "/objects/" not in bar


def test_tabbar_js_is_served(client):
    response = client.get("/static/js/tabbar.js")
    assert response.status_code == 200
    assert b"opora:navigated" in response.data


def test_message_toasts_sit_above_mobile_tabbar():
    from pathlib import Path

    css = (Path(__file__).resolve().parents[1] / "app/static/css/theme-premium.css").read_text(encoding="utf-8")
    mobile = re.search(r"@media \(max-width: 991\.98px\) \{(.*?)\n\}", css, re.S).group(1)
    rule = re.search(r"\.opora-msg-toasts \{([^}]*)\}", mobile)
    assert rule, "на телефоне уведомления должны подниматься над нижней панелью"
    assert "bottom: calc(" in rule.group(1)
