# Редизайн «Опора»: Apple, bento, быстрый доступ. План (ред. 2)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Светлый «эпловский» интерфейс с bento-дашбордом, понятной навигацией и быстрым доступом без изменения логики.

**Architecture:** Токены в `main.css` + слой `theme-premium.css` (подключён последним, уже сделан в плане ред. 1, Task 1). Разметка меню, шапки, дашборда и новой нижней панели — в шаблонах; один презентационный `tabbar.js`.

**Spec:** `docs/superpowers/specs/2026-10-12-premium-dark-redesign-design.md` (ред. 2)

**Предыдущий план:** `docs/superpowers/plans/2026-10-12-premium-dark-redesign.md`, задачи 0–4 выполнены (среда, подключение слоя, токены + контраст-тест, компоненты, вход). Их результат переиспользуется и переписывается здесь.

## Global Constraints

- Только локально, ветка `redesign`; без push и деплоя.
- Python, миграции, права — без изменений. JS — только `theme.js` (запасная тема) и новый `tabbar.js`.
- Сохранять `id`, `data-*`, `data-tour` и классы из спецификации.
- `backdrop-filter` только на `.topbar` и `.tabbar`.
- Контраст AA; reduced-motion.
- Коммиты `[ui] …` с `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Тесты: `~/opora-local/pytest.sh`; скриншоты: `node ~/opora-local/shoot.cjs after [страницы]`.

## Review Focus

1. Пользователь с сохранённой тёмной темой остаётся на тёмной (тест в A1).
2. Пункты меню и «＋ Создать» видны только при наличии прав (тест в A4 на пользователе без прав).
3. На телефоне нижняя панель не перекрывает контент и модальные окна (отступ снизу у `.app-content`, z-index ниже модальных окон).
4. После SPA-перехода подсвечивается правильная вкладка нижней панели (`tabbar.js` слушает `opora:navigated`).
5. Все `data-tour` из меню и дашборда сохранены (тест в A3/A5), иначе ломается обучающий тур.

---

### Task A1: Светлая тема по умолчанию и палитра Apple

**Files:** `tests/test_theme_premium.py`, `app/templates/layouts/base.html`, `app/static/js/theme.js`, `app/static/css/main.css:1-150`, `tests/test_theme_contrast.py` (без изменений)

- [ ] Тесты: `test_theme_defaults_to_light_without_stored_choice` (в HTML входа `t = "light"`, нет `prefers-color-scheme`), `test_theme_js_falls_back_to_light`, `test_saved_dark_preference_is_still_respected` (POST `/auth/ui/appearance` `{"theme":"dark"}` → `data-theme-pref="dark"`). Старые «dark»-тесты заменить. Запустить — FAIL.
- [ ] `base.html`: запасная тема `light` (и в `catch`). `theme.js`: `return "light";`.
- [ ] `main.css`: `:root` (запасные — светлые), `html[data-theme="light"]`, `html[data-theme="dark"]` по палитре спецификации; меню светлое (`--opora-sidebar-bg: #F2F2F5`, текст `#3A3A3C`, активный `rgba(245,124,0,.12)`), в тёмной — графит (`#161618`, текст `#C7C7CC`). Шрифт `--bs-body-font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "SF Pro Display", Inter, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif`. Новые токены: `--opora-gradient` → сплошной `#F57C00` (имя сохраняем ради совместимости), `--opora-glow: none`.
- [ ] `pytest tests/test_theme_premium.py tests/test_theme_contrast.py` — PASS. Commit.

### Task A2: Слой компонентов в стиле Apple

**Files:** `app/static/css/theme-premium.css`

- [ ] Переписать слой: убрать свечения/градиенты; плитки `.card` — белые, `border: 1px solid var(--opora-border-light)`, `border-radius: 18px`, тень `0 1px 2px rgba(0,0,0,.04), 0 4px 16px rgba(0,0,0,.04)`; шапка — `var(--opora-topbar-bg)` + `backdrop-filter: saturate(180%) blur(20px)`; меню — светлое, пункты 36 px, радиус 10 px, активный с оранжевым текстом; кнопки — сплошные, радиус 10 px, `.btn-primary` сплошной оранжевый с тёмным текстом; поля — 40 px, фокус-кольцо; таблицы — без вертикальных линий, шапка мелким серым; бейджи-«капсулы»; модальные окна радиус 20 px; reduced-motion блок остаётся последним.
- [ ] `pytest tests/test_theme_premium.py` — PASS (backdrop только `.topbar`/`.tabbar`: обновить тест, разрешив `.tabbar`). Скриншоты `dashboard requests objects login`. Commit.

### Task A3: Меню — группы и цветные иконки

**Files:** `app/templates/components/sidebar.html`, `app/static/css/theme-premium.css`, `tests/test_ui_navigation.py` (новый)

- [ ] Тест `test_sidebar_groups_and_tints`: у админа на `/` есть подписи групп «Работа», «Объекты и закупки», «Связь и документы»; есть `sidebar__link--tint-`; все прежние `data-tour` (список из текущего шаблона: `dashboard, requests, objects, projects, tenders, contracts, contractors, agreements, inquiries, eis, reports, messenger, documents, employees, roles, fields, positions, wallpapers, about, audit, login-logs` и др., собрать grep'ом до правки) присутствуют. FAIL.
- [ ] Переставить пункты по группам без изменения условий `{% if %}`; добавить классы оттенков; CSS: иконка `i` в квадратике 28×28, радиус 8, белый глиф на цвете оттенка.
- [ ] PASS, скриншоты, commit.

### Task A4: Шапка — «＋ Создать» и заметный поиск

**Files:** `app/templates/components/topbar.html`, `app/static/css/theme-premium.css`, `tests/test_ui_navigation.py`

- [ ] Тесты: `test_topbar_create_menu_for_admin` (есть `data-quick-create`, ссылки `/requests/new`, `/projects/new`, `/contracts/new`); `test_topbar_create_menu_hidden_without_rights` (пользователь без прав create — нет `data-quick-create`). FAIL.
- [ ] Dropdown Bootstrap (`data-bs-toggle="dropdown"`), пункты с теми же правами. Поиск шире, по центру.
- [ ] PASS, скриншоты, commit.

### Task A5: Дашборд-bento

**Files:** `app/modules/main/templates/main/index.html`, `app/static/css/dashboard.css`, `tests/test_ui_navigation.py`

- [ ] Тесты: `test_dashboard_uses_bento_grid` (`dash-bento` в HTML, все `data-tour="dashboard-*"` сохранены), `test_dashboard_quick_actions_come_before_recent_requests` (индекс `dashboard-actions` < `dashboard-requests`). FAIL.
- [ ] Перестроить разметку в `.dash-bento` с плитками `.dash-tile--{hero,metric,actions,attention,requests,projects,contracts}`; inline-стиль статуса заявки оставить (цвет статуса — данные). CSS-сетка: 12 колонок ≥ 1200 px, 6 колонок 768–1199, 1 колонка < 768. Цвета `dashboard.css` перевести на токены (оверлей обоев под новые фоны).
- [ ] `pytest tests/test_dashboard.py tests/test_ui_navigation.py` — PASS, скриншоты, commit.

### Task A6: Нижняя панель на телефоне

**Files:** `app/templates/layouts/app.html`, `app/static/js/tabbar.js` (новый), `app/static/css/theme-premium.css`, `tests/test_ui_navigation.py`

- [ ] Тесты: `test_mobile_tabbar_links` (`class="tabbar"`, ссылки `/`, `/requests/`, `/messenger/`, кнопка `data-tabbar-menu`, подключён `js/tabbar.js`); `test_tabbar_js_is_served`. FAIL.
- [ ] Разметка внутри `#appShell` после `.app-main` (только не в SPA-ответе), `d-lg-none`; `tabbar.js`: клик по `[data-tabbar-menu]` → `document.getElementById("sidebarToggle")?.click()`; подсветка `.tabbar__item` по `location.pathname` на `DOMContentLoaded` и `opora:navigated`; идемпотентно (`dataset.bound`). CSS: фиксирована снизу, `env(safe-area-inset-bottom)`, `backdrop-filter`, `z-index: 1030` (ниже модальных 1050), `.app-content` получает нижний отступ < 992 px. Исправить наложение поиска и иконки мессенджера в мобильной шапке.
- [ ] PASS, скриншоты mobile, commit.

### Task A7: Разделы

**Files:** `app/static/css/{messenger,work-desk,work-plans,irz,requests-journal,search,tour}.css`, `main.css` (зашитые цвета), шаблоны с inline-цветами, `<style>` в `wallpapers/index.html` и `work_orders/plan_detail.html`

- [ ] `grep` зашитых цветов, перевод на токены (кроме цветов-данных). Проверить экраны: заявки, дефекты, рабочий стол, планы, мессенджер, ИРЗ, объекты, договоры, документы, контракты, роли, профиль, поиск, тур.
- [ ] Тесты разделов (`test_request_*`, `test_work_orders`, `test_irz*`, `test_search`, `test_wallpapers`, `test_http_smoke`) — PASS, скриншоты, commit.

### Task A8: Финал

- [ ] `app/release.py`: `RELEASE = "20261012a"`.
- [ ] Полный `pytest` — не хуже базового (4 падения `test_deploy_env.py`).
- [ ] Проверка границ `git diff --name-only mobile-app...redesign`.
- [ ] Полный набор скриншотов after, сравнение с before; финальный ревью ветки; отчёт пользователю. Без push.
