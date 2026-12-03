# Карта проекта «Опора»

Источник архитектуры в репозитории — `docs/ARCHITECTURE.md`. Документ отстаёт от кода: цепочка миграций в нём обрывается на `072_webauthn_passkeys`, фактический head — `079_messenger_chat_tools`. Ниже — то, что подтверждено файлами на дату аудита.

## Стек и версии

Из `requirements.txt` и `docs/ARCHITECTURE.md`:

| Компонент | Версия |
|---|---|
| Python | 3.12 (заявлено в архитектуре; в requirements pin нет) |
| Flask | 3.1.0 |
| Flask-SQLAlchemy | 3.1.1 |
| SQLAlchemy | 2.0.52 |
| Flask-Migrate | 4.0.7 |
| PostgreSQL | 17 в production; SQLite в тестах и локально |
| Flask-Login | 0.6.3 |
| Flask-WTF / WTForms | 1.2.2 / 3.2.1 |
| bcrypt | 4.2.1 |
| webauthn | 3.0.1 |
| Gunicorn | 23.0.0 |
| openpyxl, pypdf, pymupdf, Pillow, pywebpush | см. requirements |
| pytest | 8.3.5 |

Отдельный фронтенд-сборщик, Celery, Redis и WebSocket отсутствуют. Интерфейс — Jinja2, Bootstrap 5, vanilla JS, Leaflet / MapLibre.

Рядом с CRM лежат не входящие в Gunicorn контуры: `site/` (публичный сайт «Кировсвет»), `app/tcp_gateway/` (платы), `Board/` и `modem/` (прошивки). Они не являются модулями CRM-монолита.

## Поток запроса

```text
Браузер → Nginx → Gunicorn (gthread) → Flask hooks
        → Blueprint route → service → repository → SQLAlchemy → PostgreSQL
        → HTML / partial (SPA-навигация) / JSON
```

Точка входа: `app/__init__.py` `create_app()`, production — `wsgi.py`, разработка — `run.py`. Реестр blueprint: `app/modules/registry.py`.

Сквозные хуки: проверка неактивного пользователя (`enforce_user_access`), заголовки безопасности, CSRF Flask-WTF, аудит, SPA-навигация по заголовку `X-Opora-Nav`.

## Модули (зарегистрированные blueprint)

| Blueprint | Префикс | Назначение | Где правила |
|---|---|---|---|
| main | `/` | дашборд, `/health`, `/about` | `modules/main` |
| auth | `/auth` | пароль, Passkey, профиль, фон | `modules/auth` |
| requests | `/requests` | журналы заявок | `workflow.py`, `services.py` |
| defects | `/defects` | дефекты | `workflow.py`, `services.py` |
| tasks | `/tasks` | поручения | `workflow.py`, `services.py` |
| work_orders | `/work-orders` | очередь и план мастера | `plan_service.py` |
| waybills | `/waybills` | путевые листы | `workflow.py`, `services.py` |
| objects | `/objects` | объекты освещения, обследование | `services.py` |
| projects | `/projects` | проекты и документы | `services.py` |
| external_projects | `/external-projects` | внешние проекты | `services.py`, `eligibility.py` |
| public_site | `/public` | JSON карты для сайта | `routes.py` |
| tenders | `/tenders` | заявки на торги | `services.py` |
| contracts | `/contracts` | контракты | `CONTRACT_TRANSITIONS` |
| contractors | `/contractors` | подрядчики | `services.py` |
| agreements | `/agreements` | договоры на опоры | `services.py` |
| inquiries | `/inquiries` | корпоративная почта | IMAP + разбор |
| eis | `/eis` | импорт ЕИС | `services.py` + `integrations/zakupki` |
| employees | `/employees` | учётные записи | `services.py` |
| positions | `/positions` | должности | CRUD |
| roles | `/roles` | роли и права | `services.py` |
| field_builder | `/field-builder` | поля карточек | `routes.py` |
| geo | `/geo` | справочник адресов | `routes.py` |
| irz | `/irz` | шкафы и счётчики | `routes.py` |
| devices | `/devices` | платы и команды | `routes.py` |
| wallpapers | `/wallpapers` | фоны | `routes.py` |
| messenger | `/messenger` | чаты | `services.py` |
| documents | `/documents` | личные документы | владелец |
| notifications | `/notifications` | колокольчик и push | `routes.py` |
| search | `/search` | поиск | `services.py` |
| audit | `/audit` | журнал действий | `routes.py` |
| reports | `/reports` | отчёты | `services.py` |

`app/modules/_template` в реестр не входит.

## Кто кого вызывает (основные связи)

```text
requests ──complete──► work_orders.OrderBlankService
work_orders.plan ──► RequestService.complete / DefectService / TaskService
waybills.complete ──► DefectService.mark_fixed_in_session
                      (заявки и задачи не закрывает)
defects.change_status ──► TaskService.on_defect_status
tasks.done ──► DefectService.change_status(enforce_transition=False)
objects.result ──► Project / Tender / Contract (идемпотентная цепочка)
eis.sync ──► ObjectService, TenderService, ContractService
projects.create ──► WorkObject.status = in_project
tenders.set_status ──► Project + WorkObject
contracts.transition(completed) ──► WorkObject + Project
messenger ◄── work_orders (отчёт в чат)
notifications ◄── requests, tasks, documents
audit_service ◄── почти все сервисы
```

Два контура выездных работ существуют одновременно: `WorkPlan` и `Waybill`. Оба переводят заявку/дефект в `in_progress` и взаимно исключают занятую сущность, но завершают её по-разному.

## Модель данных (сжато)

Общая база: UUID, `created_at` / `updated_at`, `deleted_at` (`app/models/base.py`).

```text
User — UserRole — Role — RolePermission — Permission
                    └── RoleFieldPermission — FieldDefinition
RequestJournal — RequestJournalCounter
RequestJournal — Request — RequestStatus — RequestHistory
Defect — DefectStatus / DefectCategory — DefectHistory
AssignedTask
WorkPlan — WorkPlanItem (request XOR defect) — WorkPlanHistory
Waybill — WaybillStop (request XOR defect) — WaybillMember
WorkObject — Project — TenderProject — TenderApplication — Contract
WorkObject — ContractObject — Contract — ContractContractor — Contractor
Attachment (entity_type + entity_id, без доменного FK)
EisImportRun — EisImportEvent
```

Статусы — строки enum в `app/models/enums.py` и справочники `request_statuses` / `defect_statuses` из `app/seed/reference_data.py`.

## Роли (сид)

`admin`, `director`, `dispatcher`, `master`, `executor`, `irz_display`.  
Матрица грантов: `app/seed/reference_data.py` строки 157–226. Подробно — `audit/03_RBAC_MATRIX.md`.

Администратор обходит проверки через `user.is_admin` → `has_role("admin")`, а не через полный список кодов в рантайме (`permission_service.py`).

## Интеграции

| Система | Код | Режим |
|---|---|---|
| zakupki.gov.ru | `app/integrations/zakupki`, `modules/eis` | HTTP, HTML, сопоставление адресов, sidecar по расписанию |
| IMAP | `modules/inquiries` | корпоративная почта |
| Nominatim | `app/core/address` | геокодирование, лимит и кэш |
| Valhalla | `docker-compose.routing.yml` | маршруты, опционально |
| Web Push | `pywebpush` | уведомления браузера |
| TCP gateway | `app/tcp_gateway` | HMAC, протоколы плат v1/v2 |
| Сайт Кировсвет | `site/`, `public_site` | публичная карта и обращения |

## Фоновые процессы

Отдельной очереди нет. В Compose предусмотрены sidecar-процессы `eis-sync`, `inquiry-sync`, `documents-notify` (по `docs/ARCHITECTURE.md`). Веб-процесс при старте делает `flask db upgrade` и `flask sync-security`.

## Миграции

80 файлов в `migrations/versions/`. Идентификаторы ревизий уникальны. Префиксы имён файлов не совпадают с порядком графа: `066_pilot_con10_phase_a` стоит после `067_irz_light_poles`, а `068_work_order_blanks` — после `069_object_survey_poles`. Граф при выборочной проверке `down_revision` линейный, двух голов по этим узлам не видно. Тела всех upgrade-функций не читались.

## Тесты

72 файла `tests/test_*.py`. CI (`.github/workflows/ci.yml`) гоняет SQLite, PostgreSQL 17 и Ruff. CSRF в общей фикстуре отключён (отмечено в архитектуре). Покрыты адреса, ЕИС, журналы заявок, автоматизация объекта, документы, наряды, ужесточение входа. Слабее: конкурентные переходы, обход статуса формой, права поиска по номерам, сессии после смены пароля.

## Неиспользуемое и дубли

- Каталог прав содержит модуль `materials.*`, blueprint материалов в реестре нет.
- `users.block` есть в каталоге и у директора; HTTP-маршрут на `AuthService.block_user` не найден.
- Старые действия заявки (выезд, назначение мастера, приём, старт) остаются в `routes.py`, но матрица `ALLOWED_TRANSITIONS` их отвергает.
- WorkPlan и Waybill дублируют дневной план мастера.
- `docs/ARCHITECTURE.md` и комментарий про ревизии `001–044` описывают более ранний снимок.

## Что изучено и что нет

Изучено на уровне маршрутов и сервисов: заявки, дефекты, задачи, планы, путевые, контракты, торги, ЕИС, поиск, сотрудники, роли, аутентификация, загрузки (выборочно), публичная карта.

Изучено обзорно: IRZ/устройства (только ворота команд), геосправочник, отчёты, договоры на опоры, мессенджер (проверка участника по отчёту второго прохода), прошивки `Board/` и `modem/`, страницы Astro в `site/`.

Не читалось построчно: каждое тело миграции, каждый шаблон и каждый JS-файл.
