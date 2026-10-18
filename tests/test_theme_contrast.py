"""Контраст токенов обеих тем (WCAG AA)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

MAIN_CSS = Path(__file__).resolve().parents[1] / "app" / "static" / "css" / "main.css"


def _block(css: str, selector: str) -> dict[str, str]:
    start = css.index(selector + " {")
    body = css[css.index("{", start) + 1 : css.index("}", start)]
    return dict(re.findall(r"(--[a-z0-9-]+):\s*([^;]+);", body))


def _rgb(value: str) -> tuple[float, float, float]:
    value = value.strip()
    m = re.fullmatch(r"#([0-9a-fA-F]{6})", value)
    assert m, f"ожидался #RRGGBB, получено {value!r}"
    h = m.group(1)
    return tuple(int(h[i : i + 2], 16) / 255 for i in (0, 2, 4))


def _lum(rgb) -> float:
    def ch(c):
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (ch(c) for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def ratio(a: str, b: str) -> float:
    la, lb = _lum(_rgb(a)), _lum(_rgb(b))
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


@pytest.fixture(scope="module")
def tokens():
    css = MAIN_CSS.read_text(encoding="utf-8")
    base = _block(css, ":root")
    return {
        "dark": {**base, **_block(css, 'html[data-theme="dark"]')},
        "light": {**base, **_block(css, 'html[data-theme="light"]')},
    }


@pytest.mark.parametrize("theme", ["dark", "light"])
@pytest.mark.parametrize("fg", ["--opora-text", "--opora-text-muted"])
@pytest.mark.parametrize("bg", ["--opora-bg", "--opora-bg-elevated", "--opora-card", "--opora-surface-hover"])
def test_text_has_aa_contrast(tokens, theme, fg, bg):
    t = tokens[theme]
    assert ratio(t[fg], t[bg]) >= 4.5, (theme, fg, bg)


@pytest.mark.parametrize("theme", ["dark", "light"])
def test_faint_text_has_minimum_contrast(tokens, theme):
    t = tokens[theme]
    assert ratio(t["--opora-text-faint"], t["--opora-card"]) >= 3.0


@pytest.mark.parametrize("theme", ["dark", "light"])
def test_primary_button_text_is_readable(tokens, theme):
    t = tokens[theme]
    assert ratio(t["--opora-on-primary"], t["--opora-primary"]) >= 4.5


@pytest.mark.parametrize("theme", ["dark", "light"])
@pytest.mark.parametrize("status", ["not-ready", "in-progress", "done"])
def test_status_text_is_readable_on_card(tokens, theme, status):
    t = tokens[theme]
    assert ratio(t[f"--status-{status}"], t["--opora-card"]) >= 4.5


@pytest.mark.parametrize("theme", ["dark", "light"])
def test_sidebar_is_dark_graphite_in_both_themes(tokens, theme):
    t = tokens[theme]
    assert _lum(_rgb(t["--opora-sidebar-bg"])) < 0.05, t["--opora-sidebar-bg"]


@pytest.mark.parametrize("theme", ["dark", "light"])
@pytest.mark.parametrize("fg", ["--opora-sidebar-text", "--opora-sidebar-text-active"])
def test_sidebar_text_is_readable(tokens, theme, fg):
    t = tokens[theme]
    assert ratio(t[fg], t["--opora-sidebar-bg"]) >= 4.5, (theme, fg)
