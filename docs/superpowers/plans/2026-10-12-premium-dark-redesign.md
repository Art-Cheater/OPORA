# Редизайн «Опора»: тёмный премиум. План реализации

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Сменить внешний вид CRM «Опора» на тёмный премиум (тёмная тема по умолчанию, оранжевый градиентный акцент), не меняя логику.

**Architecture:** Переписываем дизайн-токены в `app/static/css/main.css`, добавляем `app/static/css/theme-premium.css` (подключается последним в `base.html`, после `{% block extra_css %}`), в стилях разделов заменяем зашитые цвета токенами. Шаблоны меняем только ради inline-стилей. Python/JS-логику не трогаем (кроме запасной темы по умолчанию в `theme.js` и раннем скрипте `base.html`).

**Tech Stack:** Flask/Jinja, Bootstrap 5, CSS custom properties, pytest, браузер Browser pane для скриншотов.

**Spec:** `docs/superpowers/specs/2026-10-12-premium-dark-redesign-design.md`

## Global Constraints

- Ветка `redesign` (от `mobile-app`), только локально. Никаких `git push`, деплоя, обращений к серверу.
- Не менять `*.py` в `app/`, `migrations/`; не менять JS, кроме одной строки запасной темы в `app/static/js/theme.js`.
- Сохранять все `id`, `data-*` и классы, на которые ссылается JS (`#appShell`, `#appContent`, `#pageLoading`, `#oporaBusy`, `[data-appearance-*]`, `[data-theme-toggle]`).
- `backdrop-filter` разрешён только на `.topbar` (иначе ломаются fixed-панели внутри: см. комментарий в `app/templates/layouts/app.html`). Не вешать его на `.card`, `.modal`, `.offcanvas`, `.dropdown-menu`.
- Не использовать `location.reload()` как «исправление» SPA-поведения; Leaflet-контейнеры не пересоздавать.
- Контраст текста WCAG AA (≥ 4.5:1) для основного и приглушённого текста на обеих темах; «faint» (подсказки, placeholder) ≥ 3:1.
- Цвета данных на картах и графиках, зашитые в JS, не менять.
- Посторонние изменения пользователя в рабочем дереве не откатывать (сейчас: удалён `site/src/assets/img/og.jpg`). Коммитить только свои файлы через `git add <путь>`.
- Формат коммитов: `[ui] описание`, в конце строка `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`.
- Секреты и `.env` в репозиторий не попадают.

## Review Focus

1. Пользователь с сохранённой светлой темой (`user.ui_theme == "light"`) должен остаться на светлой: «тёмная по умолчанию» касается только случая без выбора. Тест в Task 1.
2. Белый текст на оранжевом `#F57C00` даёт контраст около 2.8:1, поэтому в основных кнопках текст тёмный (`--opora-on-primary`). Тест контраста в Task 2.
3. `backdrop-filter` на предках `position: fixed` (модальные окна, offcanvas, dropdown) ломает их позиционирование. Тест в Task 3 разрешает `backdrop-filter` только на `.topbar`.
4. Анимации должны отключаться при `prefers-reduced-motion`. Тест в Task 3.
5. Секционные CSS (`messenger.css`, `work-desk.css` и др.) подключаются через `extra_css` и при SPA-переходах; премиум-слой должен выигрывать у них по порядку подключения. Проверка в Task 1 (порядок ссылок) и скриншоты в задачах по экранам.

## Карта файлов

| Файл | Ответственность |
|------|-----------------|
| `app/static/css/main.css` (строки 1–135 и далее) | Дизайн-токены, базовые компоненты. Правим токены и зашитые цвета. |
| `app/static/css/theme-premium.css` (новый) | Премиум-слой: типографика, меню, шапка, карточки, кнопки, формы, таблицы, бейджи, модальные окна, анимации. |
| `app/static/css/{dashboard,messenger,work-desk,work-plans,irz,requests-journal,search,tour}.css` | Замена зашитых цветов на токены, по одному файлу на задачу. |
| `app/templates/layouts/base.html` | Подключение `theme-premium.css`, запасная тема `dark`. |
| `app/static/js/theme.js` | Запасная тема `dark` в `currentTheme()`. |
| `app/modules/wallpapers/templates/wallpapers/index.html`, `app/modules/work_orders/templates/work_orders/plan_detail.html` | Собственные `<style>`-блоки: перевод на токены. |
| `app/release.py` | Новый cache key. |
| `tests/test_theme_premium.py` (новый) | Подключение CSS, тема по умолчанию, запреты на `backdrop-filter`, reduced-motion. |
| `tests/test_theme_contrast.py` (новый) | Контраст токенов обеих тем. |

## Палитра (используется во всех задачах)

Тёмная тема:

| Токен | Значение |
|-------|----------|
| `--opora-bg` | `#0B0D12` |
| `--opora-bg-elevated` | `#10131A` |
| `--opora-card` | `#141821` |
| `--opora-surface-hover` | `#1B2130` |
| `--opora-border` | `#252B38` |
| `--opora-border-light` | `#1C212C` |
| `--opora-text` | `#EEF1F6` |
| `--opora-text-muted` | `#98A2B3` |
| `--opora-text-faint` | `#7B8496` |
| `--opora-input-bg` | `#0F1218` |
| `--opora-input-border` | `#2A3140` |
| `--opora-table-head` | `#151A23` |
| `--opora-sidebar-bg` | `#0D1017` |
| `--opora-topbar-bg` | `rgba(13, 16, 23, 0.72)` |
| `--status-not-ready` / `-bg` | `#FF7A83` / `rgba(255, 107, 115, 0.14)` |
| `--status-in-progress` / `-bg` | `#FFC24D` / `rgba(255, 194, 77, 0.14)` |
| `--status-done` / `-bg` | `#4ADE9A` / `rgba(61, 214, 140, 0.14)` |

Светлая тема: `--opora-bg #F4F5F8`, `--opora-bg-elevated #F9FAFB`, `--opora-card #FFFFFF`, `--opora-border #E3E6EC`, `--opora-text #1B1F27`, `--opora-text-muted #5B6472`, `--opora-text-faint #7A8392`; меню остаётся тёмным (`#0D1017`).

Новые токены: `--opora-on-primary: #1A0F00`, `--opora-gradient: linear-gradient(135deg, #FF9A1F 0%, #F57C00 100%)`, `--opora-glow: 0 0 0 1px rgba(255,154,31,.35), 0 8px 24px rgba(245,124,0,.18)`, `--opora-ring: 0 0 0 3px rgba(245,124,0,.28)`, `--opora-card-glass: rgba(20,24,33,.72)`, `--opora-radius-lg: 16px`, `--opora-ease: cubic-bezier(.2,.8,.2,1)`.

Таблица замены зашитых цветов (для задач по экранам):

| Было | Стало |
|------|-------|
| `#fff`, `#ffffff` (поверхность) | `var(--opora-card)` |
| `#f3f5f7`, `#f7f8fa` | `var(--opora-surface-hover)` / `var(--opora-bg-elevated)` |
| `#eef1f5` | `var(--opora-bg)` |
| `#dde2e8`, `#e8ecf1` | `var(--opora-border)` / `var(--opora-border-light)` |
| `#20242b` | `var(--opora-text)` |
| `#68717d` | `var(--opora-text-muted)` |
| `#9aa3af` | `var(--opora-text-faint)` |
| `#f57c00`, `#ff9800` | `var(--opora-primary)` |
| `#e66f00` | `var(--opora-primary-hover)` |
| `#ffe0b2` | `var(--opora-accent-light)` |
| красный/жёлтый/зелёный статусов | `var(--status-not-ready)`, `var(--status-in-progress)`, `var(--status-done)` и их `-bg` |

Цвета, обозначающие категории данных (типы маркеров, слои), оставляем, если они нужны для различения.

---

### Task 0: Локальная среда и «до»-скриншоты

Работа вне репозитория, в коммит ничего не попадает.

**Files:**
- Create (вне репозитория): `~/opora-local/run.sh`, `~/opora-local/shots/before/`

- [ ] **Step 1: Создать окружение**

```bash
mkdir -p ~/opora-local/shots/before ~/opora-local/shots/after
python3 -m venv ~/opora-local/venv
~/opora-local/venv/bin/pip install --upgrade pip
grep -v -i "psycopg2" ~/OPORA/requirements.txt > ~/opora-local/requirements-sqlite.txt
~/opora-local/venv/bin/pip install -r ~/opora-local/requirements-sqlite.txt
```

Ожидаемо: установка проходит. Если какой-то пакет не собирается под Python 3.14, поставить его последнюю совместимую версию и записать это в `~/opora-local/NOTES.txt`; `requirements.txt` в репозитории не менять. `psycopg2-binary` пропущен намеренно: локально используется SQLite.

- [ ] **Step 2: Скрипт запуска**

```bash
cat > ~/opora-local/run.sh <<'EOF'
#!/bin/bash
set -e
cd ~/OPORA
export FLASK_ENV=development FLASK_DEBUG=0 USE_SQLITE=1
export SECRET_KEY=local-dev-only-secret-key-at-least-32-chars-long
export FLASK_APP=run.py
PY=~/opora-local/venv/bin/python
$PY -m flask db upgrade
$PY -m flask seed-reference-data
$PY -m flask sync-security
$PY -m flask seed-admin
exec $PY run.py
EOF
chmod +x ~/opora-local/run.sh
```

- [ ] **Step 3: Запустить и проверить `/health`**

Run (в фоне): `~/opora-local/run.sh`
Run: `curl -s http://127.0.0.1:5000/health`
Expected: JSON с `status` ok. Если порт другой, взять его из вывода `run.py`. Учётная запись по умолчанию — раздел «Учётка по умолчанию» в `README.md`.

- [ ] **Step 4: Снять «до»-скриншоты**

В Browser pane войти и снять по каждому адресу тёмную и светлую темы (переключатель в шапке) и мобильную ширину (`resize_window` preset `mobile`): `/auth/login`, `/` (дашборд), `/requests/`, `/defects/`, `/objects/`, `/messenger/`, `/work-orders/`, `/irz/`, `/documents/`, `/roles/`. Сохранять в `~/opora-local/shots/before/<имя>-<dark|light|mobile>.png`. Если раздел пуст из-за отсутствия данных, снимать пустое состояние.

- [ ] **Step 5: Базовый прогон тестов**

Run: `cd ~/OPORA && ~/opora-local/venv/bin/python -m pytest -q 2>&1 | tail -15`
Expected: записать число пройденных/упавших в `~/opora-local/NOTES.txt` как эталон «до». Падения, не связанные с правками, потом не считаются регрессией.

---

### Task 1: Подключение премиум-слоя и тёмная тема по умолчанию

**Files:**
- Create: `tests/test_theme_premium.py`, `app/static/css/theme-premium.css` (пока заготовка)
- Modify: `app/templates/layouts/base.html:8-20` (ранний скрипт темы), `app/templates/layouts/base.html:32-39` (подключение CSS), `app/static/js/theme.js:11-15`

**Interfaces:**
- Produces: файл `/static/css/theme-premium.css`, подключённый после `{% block extra_css %}`; запасная тема `dark`.

- [ ] **Step 1: Написать падающие тесты**

Создать `tests/test_theme_premium.py`:

```python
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


def test_theme_defaults_to_dark_without_stored_choice(client):
    html = client.get("/auth/login").get_data(as_text=True)
    assert "prefers-color-scheme" not in html
    assert 't = "dark"' in html
    assert 'setAttribute("data-theme", "dark")' in html


def test_saved_light_preference_is_still_respected(admin_client, app):
    from app.extensions import db
    from app.models import User

    with app.app_context():
        user = User.query.filter_by(email="admin@opora.ru").first()
        user.ui_theme = "light"
        db.session.commit()
    html = admin_client.get("/requests/").get_data(as_text=True)
    assert 'data-theme-pref="light"' in html


def test_theme_js_falls_back_to_dark():
    source = THEME_JS.read_text(encoding="utf-8")
    fallback = re.search(r"function currentTheme\(\) \{.*?\n    \}", source, re.S).group(0)
    assert 'return "dark";' in fallback
    assert 'return "light";' not in fallback


def test_backdrop_filter_only_on_topbar():
    css = re.sub(r"/\*.*?\*/", "", PREMIUM_CSS.read_text(encoding="utf-8"), flags=re.S)
    for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        if "backdrop-filter" in body:
            names = [s.strip() for s in selectors.split(",")]
            assert all(n.startswith(".topbar") and "__" not in n for n in names), selectors


def test_reduced_motion_disables_animations():
    css = PREMIUM_CSS.read_text(encoding="utf-8")
    block = re.search(r"@media \(prefers-reduced-motion: reduce\) \{(.*)\}\s*$", css, re.S)
    assert block, "нет блока prefers-reduced-motion"
    assert "animation-duration: 0.01ms" in block.group(1)
    assert "transition-duration: 0.01ms" in block.group(1)
```

Если модель пользователя называется иначе, чем `app.models.User`, найти её командой `grep -rn "ui_theme" app/models` и поправить импорт.

- [ ] **Step 2: Запустить, убедиться, что падают**

Run: `cd ~/OPORA && ~/opora-local/venv/bin/python -m pytest tests/test_theme_premium.py -v 2>&1 | tail -30`
Expected: FAIL (нет файла `theme-premium.css`, нет `t = "dark"`).

- [ ] **Step 3: Создать заготовку CSS**

Создать `app/static/css/theme-premium.css`:

```css
/* ============================================================
   Опора — премиум-слой (тёмная тема по умолчанию).
   Подключается последним, после стилей разделов.
   ============================================================ */

@media (prefers-reduced-motion: reduce) {
    *, *::before, *::after {
        animation-duration: 0.01ms !important;
        animation-iteration-count: 1 !important;
        transition-duration: 0.01ms !important;
        scroll-behavior: auto !important;
    }
}
```

- [ ] **Step 4: Править `base.html`**

В раннем скрипте заменить блок выбора темы:

```html
            var t = (server === "light" || server === "dark") ? server : localStorage.getItem("opora-theme");
            if (t !== "light" && t !== "dark") {
                t = "dark";
            }
            document.documentElement.setAttribute("data-theme", t);
        } catch (e) {
            document.documentElement.setAttribute("data-theme", "dark");
        }
```

Подключение CSS: после строки `{% block extra_css %}{% endblock %}` добавить

```html
    <link href="{{ static_url('css/theme-premium.css') }}" rel="stylesheet">
```

- [ ] **Step 5: Править `theme.js`**

В `currentTheme()` заменить последнюю строку `return "light";` на `return "dark";`.

- [ ] **Step 6: Запустить тесты**

Run: `cd ~/OPORA && ~/opora-local/venv/bin/python -m pytest tests/test_theme_premium.py tests/test_http_smoke.py tests/test_dashboard.py tests/test_wallpapers.py -v 2>&1 | tail -30`
Expected: все PASS.

- [ ] **Step 7: Проверить SPA-порядок ссылок вручную**

В Browser pane открыть `/requests/`, перейти кликом по меню в `/defects/` и `/messenger/`. В консоли страницы выполнить:

```js
[...document.querySelectorAll('link[rel=stylesheet]')].map(l => l.href.split('/').pop().split('?')[0])
```

Expected: `theme-premium.css` стоит последним. Если SPA-загрузчик (`app/static/js/main.js`) дописывает секционные CSS после него, зафиксировать это в `~/opora-local/NOTES.txt` и в задачах по экранам усиливать специфичность селекторов вместо правки JS.

- [ ] **Step 8: Commit**

```bash
cd ~/OPORA && git add tests/test_theme_premium.py app/static/css/theme-premium.css app/templates/layouts/base.html app/static/js/theme.js
git commit -m "$(cat <<'EOF'
[ui] Подключение премиум-слоя, тёмная тема по умолчанию

Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>
EOF
)"
```

---

### Task 2: Дизайн-токены и тест контраста

**Files:**
- Create: `tests/test_theme_contrast.py`
- Modify: `app/static/css/main.css:1-135` (токены `:root`, `html[data-theme="light"]`, `html[data-theme="dark"]`)

**Interfaces:**
- Consumes: палитра из раздела «Палитра».
- Produces: токены `--opora-on-primary`, `--opora-gradient`, `--opora-glow`, `--opora-ring`, `--opora-card-glass`, `--opora-radius-lg`, `--opora-ease`, определённые в `:root`; значения цветов в обеих темах.

- [ ] **Step 1: Написать падающий тест контраста**

Создать `tests/test_theme_contrast.py`:

```python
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
```

- [ ] **Step 2: Запустить, убедиться, что падает**

Run: `cd ~/OPORA && ~/opora-local/venv/bin/python -m pytest tests/test_theme_contrast.py -q 2>&1 | tail -15`
Expected: FAIL (`--opora-on-primary` отсутствует; часть пар не проходит).

- [ ] **Step 3: Заменить блоки токенов в `main.css`**

В строках 1–135 заменить значения (названия существующих переменных сохранить, добавить новые) в трёх блоках. Для `:root` дописать:

```css
    --opora-radius: 12px;
    --opora-radius-sm: 10px;
    --opora-radius-lg: 16px;
    --opora-on-primary: #1A0F00;
    --opora-gradient: linear-gradient(135deg, #FF9A1F 0%, #F57C00 100%);
    --opora-glow: 0 0 0 1px rgba(255, 154, 31, 0.35), 0 8px 24px rgba(245, 124, 0, 0.18);
    --opora-ring: 0 0 0 3px rgba(245, 124, 0, 0.28);
    --opora-card-glass: rgba(20, 24, 33, 0.72);
    --opora-ease: cubic-bezier(0.2, 0.8, 0.2, 1);
    --bs-border-radius: 12px;
```

В `html[data-theme="dark"]` и `html[data-theme="light"]` выставить значения из раздела «Палитра» (все токены из таблицы, плюс соответствующие `--bs-body-bg`, `--bs-body-color`, `--bs-border-color`, `--bs-secondary-color`, `--bs-tertiary-bg`, `--bs-secondary-bg`). Для светлой темы статусы оставить с достаточным контрастом на белом: `--status-not-ready: #C42B38`, `--status-in-progress: #8A5A00`, `--status-done: #1B6B3A` (фоны прежние). Для светлой темы `--opora-card-glass: rgba(255,255,255,.82)`. `--opora-sidebar-*` в обеих темах тёмные (`--opora-sidebar-bg: #0D1017`, `--opora-sidebar-hover: #151A24`, `--opora-sidebar-active: rgba(245, 124, 0, 0.16)`, `--opora-sidebar-text: #98A2B3`).

- [ ] **Step 4: Запустить тест**

Run: `cd ~/OPORA && ~/opora-local/venv/bin/python -m pytest tests/test_theme_contrast.py tests/test_theme_premium.py -q 2>&1 | tail -15`
Expected: PASS. Если какая-то пара не проходит, сместить соответствующий токен на ступень светлее/темнее и повторить.

- [ ] **Step 5: Визуальная проверка**

Перезагрузить `/requests/` в Browser pane, снять тёмную и светлую темы в `~/opora-local/shots/after/tokens-<dark|light>.png`. Проверить: нет «дыр» (белых блоков в тёмной теме), консоль без ошибок.

- [ ] **Step 6: Commit**

```bash
cd ~/OPORA && git add tests/test_theme_contrast.py app/static/css/main.css
git commit -m "$(cat <<'EOF'
[ui] Новые дизайн-токены: палитра тёмного премиума и контраст-тест

Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>
EOF
)"
```

---

### Task 3: Каркас и общие компоненты в `theme-premium.css`

**Files:**
- Modify: `app/static/css/theme-premium.css` (дописать перед блоком `prefers-reduced-motion`)

**Interfaces:**
- Consumes: токены из Task 2; существующие классы (`.sidebar`, `.sidebar__link`, `.topbar`, `.card`, `.card-stat`, `.page-header`, `.table-opora`, `.badge-*`, `.btn-*`, `.form-control`, `.modal-content`, `.dropdown-menu`, `.nav-tabs`, `.pagination`, `.alert`).

- [ ] **Step 1: Добавить базовые стили**

Вставить перед блоком `@media (prefers-reduced-motion…)`:

```css
/* —— Основа —— */
html { color-scheme: dark; }
html[data-theme="light"] { color-scheme: light; }
body {
    font-feature-settings: "cv11", "ss01";
    letter-spacing: -0.003em;
    background:
        radial-gradient(1200px 600px at 85% -10%, rgba(245, 124, 0, 0.08), transparent 60%),
        var(--opora-bg);
    background-attachment: fixed;
}
html[data-theme="light"] body { background: var(--opora-bg); }
h1, h2, h3, h4, .page-header__title { letter-spacing: -0.02em; font-weight: 650; }
.table-opora td, .card-stat__value, .request-number { font-variant-numeric: tabular-nums; }
::selection { background: rgba(245, 124, 0, 0.35); color: #fff; }
:focus-visible { outline: 2px solid #FF9A1F; outline-offset: 2px; }

/* —— Меню —— */
.sidebar {
    background: linear-gradient(180deg, var(--opora-sidebar-bg) 0%, #0A0C11 100%);
    border-right: 1px solid rgba(255, 255, 255, 0.05);
}
.sidebar__link {
    border-radius: var(--opora-radius-sm);
    transition: background 0.18s var(--opora-ease), color 0.18s var(--opora-ease);
}
.sidebar__link.active {
    background: var(--opora-sidebar-active);
    box-shadow: inset 0 0 0 1px rgba(255, 154, 31, 0.22);
}
.sidebar__link.active::before { background: var(--opora-gradient); }
.sidebar__badge--accent { background: var(--opora-gradient); color: var(--opora-on-primary); }

/* —— Шапка (единственное место с backdrop-filter) —— */
.topbar {
    background: var(--opora-topbar-bg);
    -webkit-backdrop-filter: saturate(160%) blur(14px);
    backdrop-filter: saturate(160%) blur(14px);
    border-bottom: 1px solid var(--opora-border);
}
.topbar__search-input { border-radius: 999px; background: var(--opora-input-bg); }
.topbar__action, .topbar__profile { transition: background 0.18s var(--opora-ease); }

/* —— Заголовок страницы —— */
.page-header__icon { background: var(--opora-gradient); color: var(--opora-on-primary); border-radius: var(--opora-radius); }
.page-header__subtitle { color: var(--opora-text-muted); }

/* —— Карточки —— */
.card {
    background: var(--opora-card-glass);
    border: 1px solid var(--opora-border);
    border-radius: var(--opora-radius-lg);
    box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.04), 0 12px 32px rgba(0, 0, 0, 0.18);
}
html[data-theme="light"] .card { box-shadow: 0 1px 2px rgba(16, 24, 40, 0.06), 0 8px 24px rgba(16, 24, 40, 0.05); }
.card-header { border-bottom-color: var(--opora-border-light); }
.card-stat__icon { border-radius: var(--opora-radius); }
.dashboard-card .card { transition: transform 0.2s var(--opora-ease), box-shadow 0.2s var(--opora-ease), border-color 0.2s; }
.dashboard-card:hover .card { transform: translateY(-2px); border-color: rgba(255, 154, 31, 0.4); box-shadow: var(--opora-glow); }

/* —— Кнопки —— */
.btn { border-radius: var(--opora-radius-sm); transition: transform 0.15s var(--opora-ease), box-shadow 0.2s, background 0.2s; }
.btn:active { transform: translateY(1px); }
.btn-primary {
    background: var(--opora-gradient);
    border-color: transparent;
    color: var(--opora-on-primary);
    font-weight: 600;
}
.btn-primary:hover, .btn-primary:focus-visible {
    background: var(--opora-gradient);
    border-color: transparent;
    color: var(--opora-on-primary);
    box-shadow: var(--opora-glow);
    filter: brightness(1.06);
}
.btn-outline-primary { border-color: rgba(255, 154, 31, 0.5); color: #FFA640; }
.btn-outline-primary:hover { background: rgba(245, 124, 0, 0.14); color: #FFB866; border-color: #FF9A1F; }
.btn-outline-secondary { border-color: var(--opora-border); color: var(--opora-text-muted); }
.btn-outline-secondary:hover { background: var(--opora-surface-hover); color: var(--opora-text); border-color: var(--opora-input-border); }
html[data-theme="light"] .btn-outline-primary { color: #B85600; }

/* —— Формы —— */
.form-control, .form-select { min-height: 40px; border-radius: var(--opora-radius-sm); transition: border-color 0.18s, box-shadow 0.18s; }
.form-control:focus, .form-select:focus { border-color: #FF9A1F; box-shadow: var(--opora-ring); }
.form-check-input { background-color: var(--opora-input-bg); border-color: var(--opora-input-border); }
.form-check-input:checked { background-color: #F57C00; border-color: #F57C00; }

/* —— Таблицы —— */
.table-opora thead th {
    background: var(--opora-table-head);
    color: var(--opora-text-muted);
    font-size: 0.75rem; font-weight: 600; text-transform: uppercase; letter-spacing: 0.04em;
    position: sticky; top: 0; z-index: 1;
}
.table-opora tbody td { border-color: var(--opora-border-light); }
.table-opora tbody tr { transition: background 0.15s; }
.table-opora tbody tr:hover { background: var(--opora-surface-hover); }
.table-card { border-radius: var(--opora-radius-lg); overflow: clip; }

/* —— Бейджи статусов —— */
.badge-status, .request-status-badge, .badge-role, .badge-neutral {
    border-radius: 999px;
    padding: 0.28rem 0.7rem;
    font-weight: 600;
    letter-spacing: 0.01em;
}
.badge-not-ready { box-shadow: 0 0 0 1px rgba(255, 107, 115, 0.28); }
.badge-in-progress { box-shadow: 0 0 0 1px rgba(255, 194, 77, 0.28); }
.badge-done { box-shadow: 0 0 0 1px rgba(61, 214, 140, 0.28); }

/* —— Модальные окна, меню, вкладки, пагинация, alerts —— */
.modal-content { border-radius: var(--opora-radius-lg); box-shadow: 0 24px 64px rgba(0, 0, 0, 0.5); }
.modal-backdrop.show { opacity: 0.6; }
.dropdown-menu { border-radius: var(--opora-radius); box-shadow: 0 16px 40px rgba(0, 0, 0, 0.45); padding: 0.35rem; }
.dropdown-item { border-radius: 8px; }
.nav-tabs .nav-link.active { border-bottom-color: #FF9A1F; box-shadow: inset 0 -2px 0 #FF9A1F; }
.pagination .page-item.active .page-link { background: var(--opora-gradient); border-color: transparent; color: var(--opora-on-primary); }
.alert { border-radius: var(--opora-radius); border-width: 1px; }
```

- [ ] **Step 2: Запустить тесты**

Run: `cd ~/OPORA && ~/opora-local/venv/bin/python -m pytest tests/test_theme_premium.py tests/test_theme_contrast.py -q 2>&1 | tail -10`
Expected: PASS (в том числе тест «backdrop-filter только на `.topbar`»).

- [ ] **Step 3: Визуальная проверка**

Перезагрузить `/requests/`, `/` и `/objects/`. Проверить в тёмной и светлой темах и на мобильной ширине: меню, шапка, карточки, таблица (липкая шапка), открыть любое модальное окно «Создать» и выпадающее меню профиля (позиционирование не сломано), панель «Внешний вид» открывается на всю высоту. Снять в `~/opora-local/shots/after/core-<dark|light|mobile>.png`. Консоль без ошибок (`read_console_messages`).

- [ ] **Step 4: Commit**

```bash
cd ~/OPORA && git add app/static/css/theme-premium.css
git commit -m "$(cat <<'EOF'
[ui] Премиум-слой: меню, шапка, карточки, кнопки, формы, таблицы, бейджи

Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>
EOF
)"
```

---

### Task 4: Вход, ошибки, публичная страница

**Files:**
- Modify: `app/static/css/theme-premium.css` (секция «Вход и публичные страницы»), при необходимости `app/static/css/main.css:613-660` (`.auth-shell`, `.auth-card`, `.public-header`, `.error-page`)

- [ ] **Step 1: Дописать стили в `theme-premium.css` (перед блоком reduced-motion)**

```css
/* —— Вход и публичные страницы —— */
.auth-body {
    background:
        radial-gradient(900px 500px at 15% 10%, rgba(245, 124, 0, 0.16), transparent 60%),
        radial-gradient(800px 500px at 90% 90%, rgba(255, 154, 31, 0.08), transparent 60%),
        var(--opora-bg);
}
.auth-card {
    background: var(--opora-card-glass);
    border: 1px solid var(--opora-border);
    border-radius: 20px;
    box-shadow: 0 24px 64px rgba(0, 0, 0, 0.4);
}
.auth-shell__tagline { color: var(--opora-text-muted); }
.public-header {
    background: var(--opora-topbar-bg);
    border-bottom: 1px solid var(--opora-border);
}
.error-page__code {
    background: var(--opora-gradient);
    -webkit-background-clip: text;
    background-clip: text;
    -webkit-text-fill-color: transparent;
}
```

- [ ] **Step 2: Проверить экраны**

Открыть `/auth/login` (в режиме выхода из учётной записи), `/auth/profile`, страницу ошибки 404 (`/нет-такой-страницы`) в тёмной, светлой и мобильной версиях. Для 404 страница использует `app/templates/errors/404.html`; если у неё зашиты цвета, заменить по таблице. Скриншоты в `~/opora-local/shots/after/auth-*.png`. Форма входа остаётся рабочей (вход выполняется).

- [ ] **Step 3: Прогнать связанные тесты**

Run: `cd ~/OPORA && ~/opora-local/venv/bin/python -m pytest tests/test_auth_hardening.py tests/test_passkeys.py tests/test_http_smoke.py -q 2>&1 | tail -10`
Expected: PASS как в базовом прогоне.

- [ ] **Step 4: Commit**

```bash
cd ~/OPORA && git add app/static/css/theme-premium.css app/static/css/main.css app/templates/errors
git commit -m "$(cat <<'EOF'
[ui] Вход, страницы ошибок и публичный экран

Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>
EOF
)"
```

---

### Task 5: Дашборд и карточки-плитки

**Files:**
- Modify: `app/static/css/dashboard.css` (12 КБ, 4 зашитых цвета), `app/static/css/theme-premium.css`

- [ ] **Step 1: Найти зашитые цвета**

Run: `cd ~/OPORA/app/static/css && grep -n "#[0-9A-Fa-f]\{3,6\}\b\|rgba\?(" dashboard.css`
Заменить по таблице «Таблица замены». Фон `.has-ui-bg` (обои из «Внешнего вида») не менять: пользовательский выбор обоев остаётся приоритетнее фона из `body`.

- [ ] **Step 2: Проверить экран**

Открыть `/`, затем `/` с включёнными обоями (панель «Внешний вид» → любой фон): карточки читаемы поверх обоев. Тёмная, светлая, мобильная ширина. Скриншоты `~/opora-local/shots/after/dashboard-*.png`.

- [ ] **Step 3: Тесты**

Run: `cd ~/OPORA && ~/opora-local/venv/bin/python -m pytest tests/test_dashboard.py tests/test_wallpapers.py -q 2>&1 | tail -10`
Expected: PASS.

- [ ] **Step 4: Commit**

```bash
cd ~/OPORA && git add app/static/css/dashboard.css app/static/css/theme-premium.css
git commit -m "$(cat <<'EOF'
[ui] Дашборд в тёмном премиум-стиле

Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>
EOF
)"
```

---

### Task 6: Заявки, дефекты, рабочий стол и планы работ

**Files:**
- Modify: `app/static/css/requests-journal.css`, `app/static/css/work-desk.css` (24 цвета), `app/static/css/work-plans.css` (6 цветов); `app/static/css/main.css:393-500` (`.table-opora`, `.table-row-*`, `.request-lifecycle`), `app/static/css/main.css:727-925` (`.workbench*`)

- [ ] **Step 1: Найти зашитые цвета**

Run: `cd ~/OPORA/app/static/css && grep -n "#[0-9A-Fa-f]\{3,6\}\b\|rgba\?(" requests-journal.css work-desk.css work-plans.css`
Заменить по таблице. Строчные подсветки `.table-row-new/-brigade/-master/-done/-cancelled/-draft` оставить смысловыми (красный/оранжевый/синий/зелёный/серый), но фоны сделать полупрозрачными (`rgba(…, 0.14)`), чтобы они работали и в тёмной, и в светлой теме. Класс `.request-number--repeat` и `.request-address--repeat` оставить различимыми.

- [ ] **Step 2: Проверить экраны**

`/requests/` (журнал, фильтры, подсветка строк, открыть карточку заявки), `/defects/`, `/work-orders/`, планы работ (`plans_index`, `plan_detail`, `tracking`). Тёмная, светлая, мобильная. Проверить жизненный цикл заявки (`.request-lifecycle__step`) и модальное окно. Скриншоты `~/opora-local/shots/after/requests-*.png`.

- [ ] **Step 3: Тесты**

Run: `cd ~/OPORA && ~/opora-local/venv/bin/python -m pytest tests/test_request_filters.py tests/test_request_journals.py tests/test_requests_journals.py tests/test_request_workflow.py tests/test_defects.py tests/test_work_orders.py tests/test_list_shell.py -q 2>&1 | tail -10`
Expected: PASS как в базовом прогоне.

- [ ] **Step 4: Commit**

```bash
cd ~/OPORA && git add app/static/css
git commit -m "$(cat <<'EOF'
[ui] Заявки, дефекты, рабочий стол и планы работ

Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>
EOF
)"
```

---

### Task 7: Мессенджер и уведомления

**Files:**
- Modify: `app/static/css/messenger.css` (40 цветов), `app/static/css/main.css:926-993` (`.opora-msg-toast*`)

- [ ] **Step 1: Найти и заменить цвета**

Run: `cd ~/OPORA/app/static/css && grep -n "#[0-9A-Fa-f]\{3,6\}\b\|rgba\?(" messenger.css`
Заменить по таблице. Пузыри: свои сообщения — `var(--opora-gradient)` с текстом `var(--opora-on-primary)`; чужие — `var(--opora-surface-hover)` с `var(--opora-text)`. Тосты — `background: var(--opora-card)`, рамка `var(--opora-border)`.

- [ ] **Step 2: Проверить**

`/messenger/`: список чатов, открытый чат, отправка тестового сообщения самому себе или в чат админа, карточка заявки в сообщении, тост нового сообщения. Тёмная, светлая, мобильная. Скриншоты `~/opora-local/shots/after/messenger-*.png`.

- [ ] **Step 3: Тесты**

Run: `cd ~/OPORA && ~/opora-local/venv/bin/python -m pytest tests/test_performance_messenger.py -q 2>&1 | tail -10`
Expected: PASS.

- [ ] **Step 4: Commit**

```bash
cd ~/OPORA && git add app/static/css/messenger.css app/static/css/main.css
git commit -m "$(cat <<'EOF'
[ui] Мессенджер и уведомления

Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>
EOF
)"
```

---

### Task 8: Карты, ИРЗ и объекты

**Files:**
- Modify: `app/static/css/irz.css` (31 цвет), `app/static/css/main.css:713-725` (`.agreement-map*`), `main.css:766-776` (панели карт `.opora-map-frame`, `.object-survey-*`, `.maplibregl-ctrl-group`)

- [ ] **Step 1: Заменить цвета интерфейса вокруг карт**

Run: `cd ~/OPORA/app/static/css && grep -n "#[0-9A-Fa-f]\{3,6\}\b\|rgba\?(" irz.css`
Заменить цвета панелей, подписей, легенд и контролов по таблице. Цвета, различающие статусы приборов, типы объектов и слои на самой карте (в CSS-классах маркеров и легенде), оставить как есть: это данные. Leaflet-плитки не инвертировать.

- [ ] **Step 2: Проверить**

`/irz/` (список, карта, карточка прибора и опоры), `/objects/` (список, карточка, карта обследования), `/agreements/`. Тёмная, светлая, мобильная. Карта не пересоздаётся при SPA-переходе туда и обратно (повторно открыть раздел из меню). Скриншоты `~/opora-local/shots/after/maps-*.png`.

- [ ] **Step 3: Тесты**

Run: `cd ~/OPORA && ~/opora-local/venv/bin/python -m pytest tests/test_irz.py tests/test_irz_poles.py tests/test_irz_status.py tests/test_agreements.py tests/test_object_survey.py tests/test_public_map.py -q 2>&1 | tail -10`
Expected: PASS.

- [ ] **Step 4: Commit**

```bash
cd ~/OPORA && git add app/static/css
git commit -m "$(cat <<'EOF'
[ui] Карты, ИРЗ и объекты

Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>
EOF
)"
```

---

### Task 9: Остальные разделы, тур, поиск и inline-стили

**Files:**
- Modify: `app/static/css/search.css`, `app/static/css/tour.css` (13 цветов), `app/modules/wallpapers/templates/wallpapers/index.html:83` (блок `<style>`), `app/modules/work_orders/templates/work_orders/plan_detail.html:157` (блок `<style>`); шаблоны с `style="…"`, найденные командой ниже.

- [ ] **Step 1: Найти inline-стили**

Run: `cd ~/OPORA && grep -rn 'style="' app/templates app/modules | grep "\.html" | grep -i -E "color|background|border|#[0-9a-f]{3,6}"`
Каждое зашитое значение цвета заменить на токен или на класс в `theme-premium.css`. Атрибуты `style` с размерами/позиционированием, нужные логике, не трогать.

- [ ] **Step 2: Перевести два `<style>`-блока и `tour.css`/`search.css` на токены**

Для блоков в `wallpapers/index.html` и `plan_detail.html` применить таблицу замены внутри `<style>`. Для `tour.css` сохранить z-index и размеры подсветки; менять только цвета подсказок и оверлея. Для `search.css` — результаты поиска в стиле карточек.

- [ ] **Step 3: Пройти все остальные разделы**

Меню → каждый пункт по очереди: `/contracts/`, `/tenders/`, `/projects/`, `/contractors/`, `/employees/`, `/positions/`, `/documents/`, `/inquiries/`, `/waybills/`, `/devices/`, `/reports/`, `/roles/`, `/audit/`, `/wallpapers/`, `/eis/`, `/auth/profile`, глобальный поиск (шапка), обучающий тур (запустить). Для каждого: тёмная тема, светлая, мобильная ширина; искать белые «дыры», нечитаемый текст, обрезанные элементы. Исправления — в `theme-premium.css`. Скриншоты `~/opora-local/shots/after/rest-*.png`. Если у раздела нет прав или данных, снять пустое состояние.

- [ ] **Step 4: Тесты**

Run: `cd ~/OPORA && ~/opora-local/venv/bin/python -m pytest tests/test_search.py tests/test_wallpapers.py tests/test_roles.py tests/test_http_smoke.py -q 2>&1 | tail -10`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
cd ~/OPORA && git add app/static/css app/templates app/modules
git commit -m "$(cat <<'EOF'
[ui] Остальные разделы, тур, поиск и inline-стили на токены

Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>
EOF
)"
```

---

### Task 10: Финальная проверка и релиз

**Files:**
- Modify: `app/release.py:3`

- [ ] **Step 1: Обновить cache key**

В `app/release.py` заменить `RELEASE = "20261009a"` на `RELEASE = "20261012a"`.

- [ ] **Step 2: Полный прогон тестов**

Run: `cd ~/OPORA && ~/opora-local/venv/bin/python -m pytest -q 2>&1 | tail -15`
Expected: результат не хуже базового из Task 0 (те же падения, если они были до правок).

- [ ] **Step 3: Проверить границы изменений**

Run: `cd ~/OPORA && git diff --stat mobile-app...redesign | tail -40; git diff --name-only mobile-app...redesign | grep -v -E "^(app/static/css/|app/templates/|app/modules/[^/]+/templates/|app/release.py|app/static/js/theme.js|tests/test_theme_|docs/superpowers/)" || echo "OK: вне границ ничего нет"`
Expected: последняя команда выводит `OK: вне границ ничего нет`. Любой другой файл — откатить его правки или обосновать.

- [ ] **Step 4: Итоговый проход по скриншотам**

Сравнить `~/opora-local/shots/before/` и `after/` для всех экранов из Task 0, Step 4. Проверить переключатель тем, панель «Внешний вид», модальные окна, SPA-переходы между 5 разделами подряд (консоль без ошибок), мобильное нижнее меню (если есть в приложении).

- [ ] **Step 5: Commit**

```bash
cd ~/OPORA && git add app/release.py
git commit -m "$(cat <<'EOF'
[ui] Новый cache key релиза для статики

Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>
EOF
)"
```

- [ ] **Step 6: Отчёт**

Сообщить пользователю: что изменилось, где лежат скриншоты «до/после», результат тестов, список мест, где цвета остались прежними (JS: карты, графики). Push и деплой не выполнять.
