"""Премиум-тема: подключение CSS, тема по умолчанию, ограничения на эффекты."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PREMIUM_CSS = ROOT / "app" / "static" / "css" / "theme-premium.css"
THEME_JS = ROOT / "app" / "static" / "js" / "theme.js"


def test_premium_css_is_linked_after_all_other_styles(admin_client):
    html = admin_client.get("/requests/").get_data(as_text=True)
    assert html.count("css/theme-premium.css") == 1
    premium = html.index("css/theme-premium.css")
    for other in ("css/main.css", "css/dashboard.css", "css/search.css", "css/tour.css"):
        assert html.index(other) < premium, other


def test_premium_css_is_public_and_cached(client):
    response = client.get("/static/css/theme-premium.css")
    assert response.status_code == 200
    cache = response.headers.get("Cache-Control", "")
    assert "max-age" in cache and "public" in cache


def test_theme_defaults_to_light_without_stored_choice(client):
    html = client.get("/auth/login").get_data(as_text=True)
    assert "prefers-color-scheme" not in html
    assert 't = "light"' in html
    assert 'setAttribute("data-theme", "light")' in html


def test_saved_dark_preference_is_still_respected(admin_client):
    res = admin_client.post("/auth/ui/appearance", json={"theme": "dark", "background": "none"})
    assert res.status_code == 200
    html = admin_client.get("/requests/").get_data(as_text=True)
    assert 'data-theme-pref="dark"' in html


def test_theme_js_falls_back_to_light():
    source = THEME_JS.read_text(encoding="utf-8")
    fallback = re.search(r"function currentTheme\(\) \{.*?\n    \}", source, re.S).group(0)
    assert 'return "light";' in fallback
    assert 'return "dark";' not in fallback


def test_backdrop_filter_only_on_topbar_and_tabbar():
    css = re.sub(r"/\*.*?\*/", "", PREMIUM_CSS.read_text(encoding="utf-8"), flags=re.S)
    allowed = (".topbar", ".tabbar")
    for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        blurs = [v.strip() for v in re.findall(r"(?:^|;)\s*(?:-webkit-)?backdrop-filter:([^;]*)", body)]
        if any(v != "none" for v in blurs):
            names = [re.sub(r"^(?:html\[data-theme=\"\w+\"\]|body\.has-ui-bg)\s+", "", s.strip()) for s in selectors.split(",")]
            assert all(n.startswith(allowed) and "__" not in n for n in names), selectors


def test_reduced_motion_disables_animations():
    css = PREMIUM_CSS.read_text(encoding="utf-8")
    block = re.search(r"@media \(prefers-reduced-motion: reduce\) \{(.*)\}\s*$", css, re.S)
    assert block, "нет блока prefers-reduced-motion"
    assert "animation-duration: 0.01ms" in block.group(1)
    assert "transition-duration: 0.01ms" in block.group(1)
