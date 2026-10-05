"""Сайт Кировсвет: статика и карта заявок из базы контейнера db."""

from __future__ import annotations

import json
import mimetypes
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

import cabinet
import content
import dbmap
import intake

_NEWS_SLUG = re.compile(r"^/novosti/([a-z0-9-]{1,80})/?$")
_UPLOAD = re.compile(r"^/uploads/news/([a-f0-9]{32}\.(?:jpg|png|webp))$")

ROOT = Path(__file__).resolve().parent / "dist"
PORT = 80

_SECURITY = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob: https://tile.openstreetmap.org; font-src 'self'; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'; object-src 'none'"
    ),
    "Permissions-Policy": "geolocation=(self), camera=(), microphone=(), payment=()",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
}


class Handler(BaseHTTPRequestHandler):
    server_version = "kirovsvet"

    def do_GET(self):
        path = unquote(self.path.split("?", 1)[0])
        if path == "/health":
            self._bytes(200, b"ok\n", "text/plain; charset=utf-8", cache="no-store")
            return
        # Раньше этот хост открывал вход в Опору. Для удаления из поиска нужен 404, не редирект.
        if path == "/auth" or path.startswith("/auth/"):
            self._bytes(404, b"not found\n", "text/plain; charset=utf-8", cache="no-store", robots="noindex, nofollow")
            return
        if path == "/api/map.json":
            self._map()
            return
        if path == "/api/content.json":
            self._content()
            return
        if path == "/api/ticket.json":
            self._ticket()
            return
        if path.startswith("/admin"):
            cabinet.handle_get(self, path)
            return
        upload = _UPLOAD.match(path)
        if upload:
            self._upload(upload.group(1))
            return
        news = _NEWS_SLUG.match(path)
        if news and self._news(news.group(1)):
            return
        file_path = self._static(path)
        if file_path is None:
            missing = ROOT / "404.html"
            body = missing.read_bytes() if missing.is_file() else b"not found"
            self._bytes(404, body, "text/html; charset=utf-8", cache="no-store")
            return
        data = file_path.read_bytes()
        kind = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
        cache = "public, max-age=31536000, immutable" if "/_astro/" in path else "public, max-age=300"
        self._bytes(200, data, kind, cache=cache)

    def do_POST(self):
        path = unquote(self.path.split("?", 1)[0])
        if path == "/api/tickets":
            self._create_ticket()
            return
        if path.startswith("/admin"):
            cabinet.handle_post(self, path)
            return
        self._bytes(405, b"method", "text/plain; charset=utf-8", cache="no-store")

    def _ticket(self):
        from urllib.parse import parse_qs

        query = parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")
        number = (query.get("n") or [""])[0]
        try:
            connection = dbmap.connect()
            try:
                found = intake.lookup(connection, number)
            finally:
                connection.close()
        except Exception:
            self._bytes(503, b'{"ok":false}', "application/json; charset=utf-8", cache="no-store")
            return
        if found is None:
            self._bytes(404, b'{"ok":false}', "application/json; charset=utf-8", cache="no-store")
            return
        self._bytes(200, json.dumps(found, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", cache="no-store")

    def _create_ticket(self):
        ip = (self.headers.get("X-Real-IP") or self.headers.get("X-Forwarded-For") or self.client_address[0] or "")
        ip = ip.split(",")[0].strip()[:64]
        if not _allow_ticket(ip):
            self._bytes(429, b'{"ok":false,"error":"limit"}', "application/json; charset=utf-8", cache="no-store")
            return
        try:
            fields, files = _read_form(self)
        except ValueError:
            self._bytes(400, b'{"ok":false,"error":"form"}', "application/json; charset=utf-8", cache="no-store")
            return
        try:
            connection = dbmap.connect()
        except Exception:
            self._bytes(503, b'{"ok":false,"error":"db"}', "application/json; charset=utf-8", cache="no-store")
            return
        try:
            created = intake.create_ticket(connection, fields, files)
        except ValueError as exc:
            connection.rollback()
            code = "address" if str(exc) == "address" else "type"
            self._bytes(400, json.dumps({"ok": False, "error": code}).encode("utf-8"), "application/json; charset=utf-8", cache="no-store")
            return
        except Exception as exc:
            connection.rollback()
            detail = getattr(getattr(exc, "diag", None), "message_primary", None) or type(exc).__name__
            print(f"ticket create failed: {detail}", flush=True)
            self._bytes(503, b'{"ok":false,"error":"db"}', "application/json; charset=utf-8", cache="no-store")
            return
        finally:
            connection.close()
        self._bytes(200, json.dumps(created, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", cache="no-store")

    def _content(self):
        try:
            connection = dbmap.connect()
            try:
                payload = content.public_content(connection)
            finally:
                connection.close()
        except Exception:
            payload = {"phones": {}, "schedule": {"on_after_sunset": 15, "off_before_sunrise": 15, "days": []}, "news": []}
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._bytes(200, body, "application/json; charset=utf-8", cache="public, max-age=10")

    def _news(self, slug: str) -> bool:
        try:
            connection = dbmap.connect()
            try:
                article = content.news_article(connection, slug)
            finally:
                connection.close()
        except Exception:
            return False
        if article is None:
            return False
        styles = []
        folder = ROOT / "_astro"
        if folder.is_dir():
            styles.extend(f'<link rel="stylesheet" href="/_astro/{item.name}">' for item in sorted(folder.glob("*.css")))
        self._bytes(200, cabinet.news_page(article, "\n".join(styles)), "text/html; charset=utf-8", cache="public, max-age=30")
        return True

    def _upload(self, name: str):
        file_path = cabinet.UPLOADS / "news" / name
        if not file_path.is_file():
            self._bytes(404, b"not found", "text/plain; charset=utf-8", cache="no-store")
            return
        kind = mimetypes.guess_type(name)[0] or "application/octet-stream"
        self._bytes(200, file_path.read_bytes(), kind, cache="public, max-age=86400")

    def _map(self):
        try:
            connection = dbmap.connect()
        except Exception:
            self._bytes(503, b'{"ok":false}', "application/json; charset=utf-8", cache="no-store")
            return
        try:
            items = dbmap.load_open_requests(connection)
        except Exception:
            self._bytes(503, b'{"ok":false}', "application/json; charset=utf-8", cache="no-store")
            return
        finally:
            connection.close()
        body = json.dumps({"ok": True, "items": items}, ensure_ascii=False).encode("utf-8")
        self._bytes(200, body, "application/json; charset=utf-8", cache="public, max-age=30")

    def _static(self, path: str) -> Path | None:
        if path != "/" and ".." in path:
            return None
        relative = path.lstrip("/")
        root = ROOT.resolve()

        def inside(candidate: Path) -> Path | None:
            try:
                candidate.resolve().relative_to(root)
            except ValueError:
                return None
            return candidate

        candidate = inside(ROOT / relative)
        if candidate is not None and candidate.is_dir():
            candidate = inside(candidate / "index.html")
        if candidate is not None and candidate.is_file():
            return candidate
        index = inside(ROOT / relative / "index.html")
        if index is not None and index.is_file():
            return index
        return None

    def _bytes(self, status: int, body: bytes, content_type: str, cache: str, robots: str | None = None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        if robots:
            self.send_header("X-Robots-Tag", robots)
        for name, value in _SECURITY.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        return


_TICKET_HITS: dict[str, list[float]] = {}


def _allow_ticket(ip: str) -> bool:
    import time

    now = time.monotonic()
    hits = [stamp for stamp in _TICKET_HITS.get(ip, []) if now - stamp < 3600]
    if len(hits) >= 8:
        _TICKET_HITS[ip] = hits
        return False
    hits.append(now)
    _TICKET_HITS[ip] = hits
    return True


def _read_form(handler):
    from io import BytesIO

    from werkzeug.formparser import FormDataParser
    from werkzeug.http import parse_options_header

    length = int(handler.headers.get("Content-Length") or 0)
    if length <= 0 or length > 14 * 1024 * 1024:
        raise ValueError("form")
    raw = handler.rfile.read(length)
    # Браузер шлёт «multipart/form-data; boundary=…». Если отдать эту строку
    # целиком, Werkzeug не находит границу и заявка приходит пустой.
    mimetype, options = parse_options_header(handler.headers.get("Content-Type") or "")
    parser = FormDataParser(max_content_length=14 * 1024 * 1024, max_form_memory_size=14 * 1024 * 1024)
    _stream, form, files = parser.parse(BytesIO(raw), mimetype, length, options)
    fields = {
        key: form.get(key, "")
        for key in ("type", "count", "address", "pole", "lat", "lon", "comment", "name", "phone", "email")
    }
    fields["pole_falling"] = form.get("pole_falling") or ""
    blobs = []
    for storage in files.getlist("photos"):
        blob = storage.read()
        if blob:
            blobs.append((storage.filename or "photo", blob))
    return fields, blobs


def main():
    try:
        connection = dbmap.connect()
        try:
            content.ensure_public_contacts(connection)
            connection.commit()
        finally:
            connection.close()
    except Exception as exc:
        print(f"contacts update skipped: {type(exc).__name__}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
