"""Кабинет сайта: новости, телефоны, график включения."""

from __future__ import annotations

import html
import os
import re
import secrets
import time
from datetime import date
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import parse_qs

import admin_auth
import content
import dbmap
import guard

UPLOADS = Path(os.environ.get("KIROVSVET_UPLOADS", Path(__file__).resolve().parent / "uploads"))
_FAILS: dict[str, list[float]] = {}
_CLOCK = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def handle_get(handler, path: str) -> None:
    if path in ("/admin", "/admin/"):
        _page(handler)
        return
    if path in ("/admin/login", "/admin/login/"):
        _login_page(handler, "")
        return
    handler._bytes(404, b"not found", "text/plain; charset=utf-8", cache="no-store")


def handle_post(handler, path: str) -> None:
    try:
        fields, files = _read_form(handler)
    except ValueError:
        handler._bytes(413, "Слишком большой запрос".encode(), "text/plain; charset=utf-8", cache="no-store")
        return
    if path in ("/admin/login", "/admin/login/"):
        _login(handler, fields)
        return
    session = _session(handler)
    if session is None or fields.get("csrf") != session["csrf"]:
        _redirect(handler, "/admin/login/")
        return
    if path in ("/admin/logout", "/admin/logout/"):
        _set_cookie(handler, "", clear=True)
        _redirect(handler, "/admin/login/")
        return
    tab = _tab_for_path(path)
    try:
        connection = dbmap.connect()
    except Exception:
        _redirect(handler, f"/admin/?tab={tab}&e=db")
        return
    try:
        if path in ("/admin/phones", "/admin/phones/"):
            content.save_phones(connection, _phones(fields))
        elif path in ("/admin/schedule", "/admin/schedule/"):
            content.save_offsets(connection, _minutes(fields.get("after")), _minutes(fields.get("before")))
        elif path in ("/admin/schedule-day", "/admin/schedule-day/"):
            content.save_day(connection, _date(fields.get("day")), _clock(fields.get("on")), _clock(fields.get("off")))
        elif path in ("/admin/schedule-day/delete", "/admin/schedule-day/delete/"):
            content.delete_day(connection, _date(fields.get("day")))
        elif path in ("/admin/news", "/admin/news/"):
            text = content.clean_text(fields.get("body") or "")
            fields["body"] = text
            fields["title"] = content.news_title(text)
            fields["lead"] = text[:500]
            fields["date"] = date.today().isoformat()
            content.save_news(connection, fields, _store_images(files.get("image") or [], "news"))
        elif path in ("/admin/news/delete", "/admin/news/delete/"):
            content.delete_news(connection, fields.get("id") or "")
        elif path in ("/admin/plans", "/admin/plans/"):
            content.save_plan(connection, fields)
        elif path in ("/admin/plans/delete", "/admin/plans/delete/"):
            content.delete_plan(connection, fields.get("id") or "")
        elif path in ("/admin/works", "/admin/works/"):
            content.save_work(
                connection,
                fields.get("body") or "",
                _store_images(files.get("image") or [], "works"),
                fields.get("published") == "1",
            )
        elif path in ("/admin/works/delete", "/admin/works/delete/"):
            content.delete_work(connection, fields.get("id") or "")
        else:
            handler._bytes(404, b"not found", "text/plain; charset=utf-8", cache="no-store")
            return
    except ValueError as exc:
        _redirect(handler, f"/admin/?tab={tab}&e=" + _code(str(exc)))
        return
    except Exception:
        _redirect(handler, f"/admin/?tab={tab}&e=save")
        return
    finally:
        connection.close()
    _redirect(handler, f"/admin/?tab={tab}&ok=1")


def news_page(article: dict, styles: str) -> bytes:
    text = (article.get("body") or article.get("lead") or "").strip()
    title = article["title"]
    rest = text[len(title):].strip() if text.startswith(title) else text
    paragraphs = "".join(f"<p>{html.escape(part)}</p>" for part in rest.split("\n") if part.strip())
    photos = article.get("images") or ([article["image"]] if article.get("image") else [])
    image = "".join(f'<img src="{html.escape(src)}" alt="">' for src in photos)
    description = " ".join(text.split())[:180]
    page = f"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)} — Кировсвет</title>
<meta name="description" content="{html.escape(description)}">
{styles}
<style>
  body {{ margin: 0; background: var(--bg, #f5f5f7); color: var(--text, #1d1d1f); font: 17px/1.5 Golos Text, sans-serif; }}
  .wrap {{ max-width: 760px; margin: 0 auto; padding: 28px 20px 64px; }}
  a {{ color: inherit; }}
  h1 {{font-family: Montserrat, sans-serif; letter-spacing: -0.03em; line-height: 1.25; font-size: 1.6rem; margin: 22px 0 28px;}}
  img {{width: 100%; border-radius: 18px; margin: 8px 0 18px;}}
  p {{white-space: pre-wrap; text-align: justify; line-height: 1.75; margin-bottom: 18px;}}
</style></head><body>
<main class="wrap">
  <p><a href="/novosti/">Все новости</a></p>
  {image}
  <h1>{html.escape(title)}</h1>
  {paragraphs}
</main></body></html>"""
    return page.encode("utf-8")


def _page(handler) -> None:
    session = _session(handler)
    if session is None:
        _redirect(handler, "/admin/login/")
        return
    try:
        connection = dbmap.connect()
        try:
            try:
                stats_html = _stats_html(connection)
            except Exception:
                stats_html = "<section><h2>Посещения</h2><p class='err'>Журнал посещений сейчас недоступен.</p></section>"
            state = content.admin_state(connection)
        finally:
            connection.close()
    except Exception:
        _html(handler, _layout(session, "news", "<p class='err'>База ещё без таблиц кабинета. Запустите деплой Опоры и обновите страницу.</p>"))
        return
    query = parse_qs(handler.path.split("?", 1)[1] if "?" in handler.path else "")
    tab = _tab(query.get("tab", ["news"])[0] if query.get("tab") else "news")
    note = ""
    if query.get("ok"):
        note = "<p class='ok'>Сохранено. На сайте появится в течение нескольких секунд.</p>"
    if query.get("e"):
        note = "<p class='err'>Не сохранилось. Проверьте поля и попробуйте ещё раз.</p>"
    sections = {
        "visits": stats_html,
        "phones": _phones_form(session, state),
        "schedule": _schedule_form(session, state),
        "news": _news_form(session, state),
        "plans": _plans_form(session, state),
        "works": _works_form(session, state),
    }
    _html(handler, _layout(session, tab, note + sections[tab]))


def _stats_html(connection) -> str:
    from zoneinfo import ZoneInfo

    data = guard.summary(connection)
    views = data["views"] or (0, 0, 0, 0, 0, 0)
    tickets = data["tickets"] or (0, 0, 0, 0, 0, 0, 0, 0, 0)

    def cell(value) -> str:
        return html.escape(str(value or 0))

    def when(moment) -> str:
        if moment is None:
            return ""
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=ZoneInfo("UTC"))
        return moment.astimezone(ZoneInfo("Europe/Kirov")).strftime("%d.%m %H:%M")

    pages = "".join(
        f"<li>{html.escape(path)} — {count}</li>" for path, count in data["pages"]
    ) or "<li>Пока нет</li>"
    ips = "".join(
        "<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>".format(
            html.escape(ip),
            count,
            html.escape(when(last)),
            html.escape(path or ""),
        )
        for ip, count, last, path in data["ips"]
    ) or "<tr><td colspan='4'>Сегодня ещё никто не заходил</td></tr>"
    recent = "".join(
        "<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>".format(
            html.escape(when(moment)),
            html.escape(ip),
            html.escape(guard.ACTIONS.get(action, action)),
            html.escape(path or ""),
        )
        for moment, ip, action, path in data["recent"]
    ) or "<tr><td colspan='4'>Пока пусто</td></tr>"
    return f"""<section id="visits"><h2>Посещения</h2>
      <p>IP и страницы хранятся 90 дней. Текст заявки, телефон и имя сюда не пишутся.</p>
      <table>
        <tr><th></th><th>Сегодня</th><th>7 дней</th><th>30 дней</th></tr>
        <tr><td>Просмотры</td><td>{cell(views[0])}</td><td>{cell(views[2])}</td><td>{cell(views[4])}</td></tr>
        <tr><td>Разных IP</td><td>{cell(views[1])}</td><td>{cell(views[3])}</td><td>{cell(views[5])}</td></tr>
        <tr><td>Новые заявки</td><td>{cell(tickets[0])}</td><td>{cell(tickets[3])}</td><td>{cell(tickets[6])}</td></tr>
        <tr><td>Повторные обращения</td><td>{cell(tickets[1])}</td><td>{cell(tickets[4])}</td><td>{cell(tickets[7])}</td></tr>
        <tr><td>Отклонено</td><td>{cell(tickets[2])}</td><td>{cell(tickets[5])}</td><td>{cell(tickets[8])}</td></tr>
      </table>
      <h3>Страницы за 7 дней</h3>
      <ul>{pages}</ul>
      <h3>IP за сегодня</h3>
      <div class="scroll"><table>
        <tr><th>IP</th><th>Действий</th><th>Последнее</th><th>Страница</th></tr>
        {ips}
      </table></div>
      <h3>Что делали</h3>
      <div class="scroll"><table>
        <tr><th>Время</th><th>IP</th><th>Действие</th><th>Страница</th></tr>
        {recent}
      </table></div>
    </section>"""


def _login(handler, fields: dict) -> None:
    ip = handler.headers.get("X-Real-IP") or handler.client_address[0]
    if _blocked(ip):
        _login_page(handler, "Слишком много попыток. Подождите десять минут.")
        return
    try:
        connection = dbmap.connect()
        user = admin_auth.authenticate(connection, fields.get("email", ""), fields.get("password", ""))
        connection.close()
    except Exception:
        _login_page(handler, "База сейчас недоступна.")
        return
    if user == "bad":
        _remember_fail(ip)
        _login_page(handler, "Неверная почта или пароль. Нужны те же, что при входе в Опору.")
        return
    if user == "role":
        _login_page(handler, "Пароль подошёл, но у этой учётки нет роли администратора или директора.")
        return
    csrf = secrets.token_urlsafe(18)
    _set_cookie(handler, admin_auth.sign_session(user[0], user[1], csrf))
    _redirect(handler, "/admin/")


def _phones(fields: dict) -> dict:
    phones = {}
    for key in content.PHONE_KEYS:
        phone = (fields.get(f"{key}_phone") or "").strip()
        if not re.search(r"\d", phone):
            raise ValueError("phone")
        phones[key] = {
            "title": fields.get(f"{key}_title") or "",
            "note": fields.get(f"{key}_note") or "",
            "phone": phone,
            "hours": fields.get(f"{key}_hours") or "",
        }
    return phones


def _minutes(raw: str | None) -> int:
    try:
        value = int(raw or "")
    except ValueError as exc:
        raise ValueError("minutes") from exc
    if not 0 <= value <= 180:
        raise ValueError("minutes")
    return value


def _clock(raw: str | None) -> str:
    value = (raw or "").strip()
    if not _CLOCK.match(value):
        raise ValueError("time")
    return value


def _date(raw: str | None) -> date:
    value = (raw or "").strip()
    if not _DAY.match(value):
        raise ValueError("date")
    year, month, day = (int(part) for part in value.split("-"))
    return date(year, month, day)


def _store_images(uploads, folder_name: str) -> list[str]:
    ready = [item for item in uploads if item and item[1]]
    if len(ready) > content.MAX_PHOTOS:
        raise ValueError("image")
    names = []
    for upload in ready:
        name = _store_image(upload, folder_name)
        if name:
            names.append(name)
    return names


def _store_image(upload, folder_name: str) -> str | None:
    if folder_name not in ("news", "works"):
        raise ValueError("image")
    if not upload:
        return None
    _filename, data = upload
    if not data:
        return None
    if len(data) > 4_000_000:
        raise ValueError("image")
    ext = content.image_ext(data)
    if ext is None:
        raise ValueError("image")
    folder = UPLOADS / folder_name
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{secrets.token_hex(16)}.{ext}"
    (folder / name).write_bytes(data)
    return name


def _phones_form(session: dict, state: dict) -> str:
    labels = {
        "dispatcher": "Диспетчерская",
        "reception": "Дирекция благоустройства",
        "tech": "Мастера",
        "edds": "ЕДДС",
    }
    rows = []
    for key in content.PHONE_KEYS:
        item = state["phones"].get(key) or {}
        rows.append(f"""
        <fieldset>
          <legend>{labels[key]}</legend>
          <label>Подпись <input name="{key}_title" value="{html.escape(item.get("title") or labels[key])}"></label>
          <label>Номер <input name="{key}_phone" required value="{html.escape(item.get("phone") or "")}"></label>
          <label>Пояснение <input name="{key}_note" value="{html.escape(item.get("note") or "")}"></label>
          <label>Часы <input name="{key}_hours" value="{html.escape(item.get("hours") or "")}"></label>
        </fieldset>""")
    return f"""<section id="phones"><h2>Телефоны</h2>
      <form method="post" action="/admin/phones/">{_csrf(session)}{''.join(rows)}
      <button type="submit">Сохранить телефоны</button></form></section>"""


def _schedule_form(session: dict, state: dict) -> str:
    schedule = state["schedule"]
    days = "".join(
        f"""<li><b>{html.escape(_rus_date(item["date"]))}</b> включение {html.escape(item["on"])}, отключение {html.escape(item["off"])}
        <form method="post" action="/admin/schedule-day/delete/">{_csrf(session)}
        <input type="hidden" name="day" value="{html.escape(item["date"])}"><button type="submit">Убрать</button></form></li>"""
        for item in schedule["days"]
    ) or "<li>Особых дней нет — действует общий график службы.</li>"
    return f"""<section id="schedule"><h2>Расписание включения</h2>
      <p>На сайте часы берутся из утверждённого графика. Рядом написано, что диспетчер может сдвинуть их на 15–20 минут.</p>
      <h3>Особый день</h3>
      <p>Если на дату заданы часы, они заменяют график. Отключение — утро следующего дня.</p>
      <form method="post" action="/admin/schedule-day/">{_csrf(session)}
        <label>Дата <input name="day" type="date" required></label>
        <label>Включение <input name="on" type="time" required></label>
        <label>Отключение <input name="off" type="time" required></label>
        <button type="submit">Записать день</button>
      </form>
      <ul>{days}</ul></section>"""


def _news_form(session: dict, state: dict) -> str:
    items = []
    for item in state["news_all"]:
        mark = "на сайте" if item["published"] else "скрыта"
        text = item["body"] or item["title"]
        photos = _photo_mark(item.get("images") or [])
        items.append(f"""<li><b>{html.escape(_clip(text))}</b> · {photos}{mark}
          <form method="post" action="/admin/news/delete/">{_csrf(session)}
          <input type="hidden" name="id" value="{html.escape(item["id"])}"><button type="submit">Удалить</button></form></li>""")
    return f"""<section id="news"><h2>Новости</h2>
      <p>На сайте будут эти фото и текст. В окне выбора можно отметить сразу несколько снимков.</p>
      <form method="post" action="/admin/news/" enctype="multipart/form-data">{_csrf(session)}
        <label>Описание <textarea name="body" rows="6" required maxlength="4000"></textarea></label>
        <label>Фото, можно сразу несколько, до 8 <input name="image" type="file" accept="image/jpeg,image/png,image/webp" multiple></label>
        <label class="check"><input name="published" type="checkbox" value="1" checked> Показать на сайте</label>
        <button type="submit">Опубликовать новость</button>
      </form>
      <ul>{''.join(items) or '<li>Новостей из кабинета пока нет.</li>'}</ul></section>"""


def _plans_form(session: dict, state: dict) -> str:
    blocks = []
    for year in content.PLAN_YEARS:
        rows = []
        for item in state["plans_all"].get(year) or []:
            length = f"{item['length_km']:.2f}".rstrip("0").rstrip(".").replace(".", ",")
            rows.append(
                f"""<li><b>{html.escape(item["address"])}</b>
                <span class="meta">{html.escape(item["deadline"])} · {item["count"]} шт. · {html.escape(length)} км</span>
                <form method="post" action="/admin/plans/delete/">{_csrf(session)}
                <input type="hidden" name="id" value="{html.escape(item["id"])}"><button type="submit">Удалить</button></form></li>"""
            )
        blocks.append(f"""<h3>План {year}</h3>
        <form method="post" action="/admin/plans/">{_csrf(session)}
          <input type="hidden" name="year" value="{year}">
          <label>Адрес <input name="address" required maxlength="300"></label>
          <label>Срок выполнения <input name="deadline" required maxlength="120" placeholder="например, III квартал 2026"></label>
          <label>Светильники, шт. <input name="count" required inputmode="numeric"></label>
          <label>Протяжённость сетей, км <input name="length_km" required inputmode="decimal" placeholder="1,2"></label>
          <button type="submit">Добавить в план {year}</button>
        </form>
        <ul>{''.join(rows) or '<li>Пока пусто.</li>'}</ul>""")
    return f"""<section id="plans"><h2>Строительство</h2>
      <p>Эти строки появятся на странице «Строительство».</p>
      {''.join(blocks)}</section>"""


def _works_form(session: dict, state: dict) -> str:
    items = []
    for item in state["works_all"]:
        mark = "на сайте" if item["published"] else "скрыта"
        photos = _photo_mark(item.get("images") or [])
        items.append(f"""<li><b>{html.escape(_clip(item["text"]))}</b> · {photos}{mark}
          <form method="post" action="/admin/works/delete/">{_csrf(session)}
          <input type="hidden" name="id" value="{html.escape(item["id"])}"><button type="submit">Удалить</button></form></li>""")
    return f"""<section id="works"><h2>Наши работы</h2>
      <p>Фото и описание появятся в разделе «Наши работы». Снимки можно выбрать сразу пачкой.</p>
      <form method="post" action="/admin/works/" enctype="multipart/form-data">{_csrf(session)}
        <label>Описание <textarea name="body" rows="5" required maxlength="4000"></textarea></label>
        <label>Фото, можно сразу несколько, до 8 <input name="image" type="file" accept="image/jpeg,image/png,image/webp" multiple></label>
        <label class="check"><input name="published" type="checkbox" value="1" checked> Показать на сайте</label>
        <button type="submit">Добавить работу</button>
      </form>
      <ul>{''.join(items) or '<li>Работ пока нет.</li>'}</ul></section>"""


def _photo_mark(images: list) -> str:
    count = len(images)
    if count == 0:
        return ""
    if count == 1:
        return "1 фото · "
    return f"{count} фото · "


TABS = (
    ("visits", "Посещения"),
    ("phones", "Телефоны"),
    ("schedule", "График"),
    ("news", "Новости"),
    ("plans", "Строительство"),
    ("works", "Наши работы"),
)


def _tab(raw: str) -> str:
    keys = {key for key, _label in TABS}
    return raw if raw in keys else "news"


def _tab_for_path(path: str) -> str:
    if "/phones" in path:
        return "phones"
    if "/schedule" in path:
        return "schedule"
    if "/news" in path:
        return "news"
    if "/plans" in path:
        return "plans"
    if "/works" in path:
        return "works"
    return "news"


def _menu(tab: str) -> str:
    links = []
    for key, label in TABS:
        current = ' class="is-current" aria-current="page"' if key == tab else ""
        links.append(f'<a href="/admin/?tab={key}"{current}>{label}</a>')
    return f'<nav class="menu" aria-label="Разделы кабинета">{"".join(links)}</nav>'


def _clip(text: str) -> str:
    flat = " ".join((text or "").split())
    return flat if len(flat) <= 140 else flat[:137] + "…"


def _layout(session: dict, tab: str, body: str) -> str:
    name = html.escape(session.get("name") or "")
    return f"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="robots" content="noindex">
<title>Кабинет сайта — Кировсвет</title>
<style>
  body {{ margin: 0; background: #f5f5f7; color: #1d1d1f; font: 16px/1.45 sans-serif; }}
  main {{ max-width: 820px; margin: 0 auto; padding: 24px 16px 64px; }}
  h1 {{ font-size: 1.6rem; margin: 0; }}
  section {{ background: #fff; border-radius: 16px; padding: 18px; margin: 8px 0 16px; }}
  label {{ display: grid; gap: 4px; margin: 8px 0; }}
  input, textarea {{ font: inherit; padding: 8px 10px; border: 1px solid #d0d0d5; border-radius: 8px; width: 100%; box-sizing: border-box; }}
  button {{ font: inherit; background: #14213d; color: #fff; border: 0; border-radius: 999px; padding: 8px 16px; cursor: pointer; }}
  fieldset {{ border: 1px solid #e5e5ea; border-radius: 12px; margin: 10px 0; }}
  .ok {{ background: #e7f6ee; padding: 10px 12px; border-radius: 10px; }}
  .err {{ background: #fdecee; padding: 10px 12px; border-radius: 10px; }}
  li form {{ display: inline; }}
  .meta {{ display: block; color: #6e6e73; font-size: 14px; }}
  .top {{ display: flex; justify-content: space-between; gap: 12px; align-items: center; }}
  .menu {{
    display: flex; gap: 8px; flex-wrap: wrap; position: sticky; top: 0; z-index: 2;
    margin: 16px 0 8px; padding: 8px 0; background: #f5f5f7;
  }}
  .menu a {{
    text-decoration: none; color: #14213d; background: #fff; border-radius: 999px;
    padding: 8px 14px; font-weight: 600; font-size: 15px;
  }}
  .menu a.is-current {{ background: #14213d; color: #fff; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 14px; }}
  th, td {{ text-align: left; padding: 6px 4px; border-bottom: 1px solid #e5e5ea; vertical-align: top; }}
  .scroll {{ overflow: auto; max-height: 420px; }}
</style></head><body><main>
<div class="top"><h1>Кабинет сайта</h1>
<form method="post" action="/admin/logout/">{_csrf(session)}<button type="submit">Выйти</button></form></div>
<p>{name}. <a href="/">Открыть сайт</a></p>
{_menu(tab)}
{body}
</main></body></html>"""


def _login_page(handler, error: str) -> None:
    message = f"<p class='err'>{html.escape(error)}</p>" if error else ""
    page = f"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="robots" content="noindex">
<title>Вход — кабинет Кировсвета</title>
<style>
  body {{ margin: 0; min-height: 100vh; display: grid; place-items: center; background: #f5f5f7; font: 16px/1.45 sans-serif; }}
  form {{ width: min(420px, calc(100% - 32px)); background: #fff; border-radius: 16px; padding: 24px; display: grid; gap: 10px; }}
  input {{ font: inherit; padding: 10px; border: 1px solid #d0d0d5; border-radius: 8px; }}
  button {{ font: inherit; background: #14213d; color: #fff; border: 0; border-radius: 999px; padding: 10px 16px; }}
  .err {{ color: #9f1239; }}
</style></head><body>
<form method="post" action="/admin/login/">
  <h1>Кабинет Кировсвета</h1>
  <p>Тот же логин, что в Опоре. Войти могут администратор и директор.</p>
  {message}
  <label>Почта, как в Опоре <input name="email" type="text" autocomplete="username" required></label>
  <label>Пароль <input name="password" type="password" autocomplete="current-password" required></label>
  <button type="submit">Войти</button>
</form></body></html>"""
    _html(handler, page)


def _csrf(session: dict) -> str:
    return f'<input type="hidden" name="csrf" value="{html.escape(session["csrf"])}">'


def _session(handler) -> dict | None:
    cookie = SimpleCookie(handler.headers.get("Cookie"))
    morsel = cookie.get("ks_admin")
    if morsel is None:
        return None
    return admin_auth.read_session(morsel.value)


def _set_cookie(handler, value: str, clear: bool = False) -> None:
    secure = handler.headers.get("X-Forwarded-Proto", "") == "https"
    bits = ["ks_admin=" + ("" if clear else value), "Path=/admin", "HttpOnly", "SameSite=Lax"]
    if clear:
        bits.append("Max-Age=0")
    if secure:
        bits.append("Secure")
    handler._pending_cookie = "; ".join(bits)


def _redirect(handler, location: str) -> None:
    handler.send_response(303)
    handler.send_header("Location", location)
    handler.send_header("Cache-Control", "no-store")
    if getattr(handler, "_pending_cookie", ""):
        handler.send_header("Set-Cookie", handler._pending_cookie)
    handler.end_headers()


def _html(handler, page: str) -> None:
    data = page.encode("utf-8")
    handler.send_response(200)
    handler.send_header("Content-Type", "text/html; charset=utf-8")
    handler.send_header("Content-Length", str(len(data)))
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("X-Robots-Tag", "noindex")
    if getattr(handler, "_pending_cookie", ""):
        handler.send_header("Set-Cookie", handler._pending_cookie)
    handler.end_headers()
    handler.wfile.write(data)


def _read_form(handler):
    ctype = handler.headers.get("Content-Type", "")
    length = int(handler.headers.get("Content-Length") or "0")
    if length < 0 or length > 34_000_000:
        raise ValueError("size")
    body = handler.rfile.read(length)
    if "multipart/form-data" not in ctype:
        parsed = parse_qs(body.decode("utf-8", "replace"), keep_blank_values=True)
        return {key: values[-1] for key, values in parsed.items()}, {}
    marker = "boundary="
    if marker not in ctype:
        raise ValueError("boundary")
    boundary = ctype.split(marker, 1)[1].split(";", 1)[0].strip().strip('"').encode("utf-8")
    fields: dict[str, str] = {}
    files: dict[str, list[tuple[str, bytes]]] = {}
    for part in body.split(b"--" + boundary)[1:]:
        if part.startswith(b"--"):
            continue
        head, _, data = part.partition(b"\r\n\r\n")
        if not head:
            continue
        data = data.removesuffix(b"\r\n")
        disposition = head.decode("utf-8", "replace")
        name = _piece(disposition, "name")
        if not name:
            continue
        filename = _piece(disposition, "filename")
        if filename:
            if data:
                files.setdefault(name, []).append((filename, data))
        else:
            fields[name] = data.decode("utf-8", "replace")
    return fields, files


def _piece(header: str, key: str) -> str:
    match = re.search(rf'{key}="([^"]*)"', header)
    return match.group(1) if match else ""


def _blocked(ip: str) -> bool:
    now = time.time()
    recent = [stamp for stamp in _FAILS.get(ip, []) if now - stamp < 600]
    _FAILS[ip] = recent
    return len(recent) >= 8


def _remember_fail(ip: str) -> None:
    _FAILS.setdefault(ip, []).append(time.time())


def _code(_text: str) -> str:
    return "fields"


def _rus_date(iso: str) -> str:
    try:
        year, month, day = (int(part) for part in iso.split("-"))
    except ValueError:
        return iso
    months = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
    return f"{day} {months[month - 1]} {year}"
