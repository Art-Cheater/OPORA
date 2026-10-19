"""Состояние пульта на томе контейнера: владелец, номера, очередь, тревоги."""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from pathlib import Path


class Store:
    def __init__(self, path: str):
        self.path = path
        self._lock = threading.Lock()

    def init(self) -> None:
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS links (
                    phone TEXT PRIMARY KEY,
                    chat_id INTEGER NOT NULL,
                    linked_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS outbox (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    phone TEXT NOT NULL,
                    body TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    sent_at TEXT
                );
                CREATE TABLE IF NOT EXISTS incidents (
                    key TEXT PRIMARY KEY,
                    ok INTEGER NOT NULL,
                    since REAL,
                    last REAL,
                    acked INTEGER NOT NULL,
                    count INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS attacks (
                    key TEXT PRIMARY KEY,
                    at TEXT NOT NULL
                );
                """
            )
            self._ensure_outbox_columns(conn)

    def get_meta(self, key: str) -> str | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return None if row is None else str(row["value"])

    def set_meta(self, key: str, value: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    def chat_for_phone(self, phone: str) -> int | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT chat_id FROM links WHERE phone = ?", (phone,)).fetchone()
        return None if row is None else int(row["chat_id"])

    def phone_for_chat(self, chat_id: int) -> str | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT phone FROM links WHERE chat_id = ? ORDER BY linked_at DESC LIMIT 1",
                (int(chat_id),),
            ).fetchone()
        return None if row is None else str(row["phone"])

    def link_phone(self, phone: str, chat_id: int, linked_at: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO links(phone, chat_id, linked_at) VALUES(?, ?, ?)
                ON CONFLICT(phone) DO UPDATE SET chat_id = excluded.chat_id, linked_at = excluded.linked_at
                """,
                (phone, int(chat_id), linked_at),
            )

    def enqueue(self, phone: str, body: str, created_at: str, files: str | None = None) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO outbox(phone, body, created_at, files) VALUES(?, ?, ?, ?)",
                (phone, body, created_at, files),
            )

    def pending_phones(self) -> list[str]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT phone FROM outbox WHERE sent_at IS NULL ORDER BY phone"
            ).fetchall()
        return [str(row["phone"]) for row in rows]

    def pending(self, phone: str) -> list[tuple[int, str]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT id, body FROM outbox WHERE phone = ? AND sent_at IS NULL ORDER BY id",
                (phone,),
            ).fetchall()
        return [(int(row["id"]), str(row["body"])) for row in rows]

    def mark_sent(self, item_id: int, sent_at: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE outbox SET sent_at = ? WHERE id = ?", (sent_at, int(item_id)))

    def text_sent(self, item_id: int) -> bool:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT text_sent FROM outbox WHERE id = ?", (int(item_id),)).fetchone()
        return bool(row and row["text_sent"])

    def mark_text_sent(self, item_id: int) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE outbox SET text_sent = 1 WHERE id = ?", (int(item_id),))

    def file_meta(self, item_id: int) -> list[dict]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT files FROM outbox WHERE id = ?", (int(item_id),)).fetchone()
        if row is None:
            return []
        return self.parse_files(row["files"])

    def save_file_meta(self, item_id: int, items: list[dict]) -> None:
        raw = json.dumps(items, ensure_ascii=False) if items else None
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE outbox SET files = ? WHERE id = ?", (raw, int(item_id)))

    def state_dir(self) -> Path:
        return Path(self.path).parent

    def resolve_file(self, rel: str) -> Path | None:
        root = self.state_dir().resolve()
        key = str(rel or "").replace("\\", "/").strip()
        parts = [part for part in key.split("/") if part]
        if not key or key.startswith("/") or any(part in {".", ".."} for part in parts):
            return None
        path = root.joinpath(*parts).resolve()
        if not path.is_relative_to(root):
            return None
        return path

    def stash_files(self, files: list[dict]) -> str:
        """Кладёт байты на том пульта и возвращает JSON со ссылками, без содержимого."""
        root = self.state_dir()
        folder = root / "outbox" / uuid.uuid4().hex
        folder.mkdir(parents=True, exist_ok=True)
        saved: list[dict] = []
        for item in files:
            data = item.get("data") or b""
            if not isinstance(data, (bytes, bytearray)) or not data:
                continue
            name = Path(str(item.get("name") or "file")).name.replace("\x00", "") or "file"
            name = name.replace("\\", "_").replace("/", "_")
            if len(name) > 180:
                name = name[-180:]
            dest = folder / f"{uuid.uuid4().hex}_{name}"
            dest.write_bytes(bytes(data))
            saved.append(
                {
                    "name": name,
                    "rel": dest.relative_to(root).as_posix(),
                    "kind": "photo" if item.get("kind") == "photo" else "document",
                    "mime": str(item.get("mime") or "application/octet-stream"),
                }
            )
        return json.dumps(saved, ensure_ascii=False)

    def discard_files(self, meta_json: str | None) -> None:
        folders: set[Path] = set()
        for item in self.parse_files(meta_json):
            path = self.resolve_file(str(item.get("rel") or ""))
            if path is None:
                continue
            if path.is_file():
                path.unlink()
            folders.add(path.parent)
        for folder in folders:
            try:
                folder.rmdir()
            except OSError:
                pass

    @staticmethod
    def parse_files(meta_json: str | None) -> list[dict]:
        if not meta_json:
            return []
        try:
            parsed = json.loads(meta_json)
        except json.JSONDecodeError:
            return []
        return [item for item in parsed if isinstance(item, dict)] if isinstance(parsed, list) else []

    @staticmethod
    def _ensure_outbox_columns(conn: sqlite3.Connection) -> None:
        cols = {str(row["name"]) for row in conn.execute("PRAGMA table_info(outbox)")}
        if "files" not in cols:
            conn.execute("ALTER TABLE outbox ADD COLUMN files TEXT")
        if "text_sent" not in cols:
            conn.execute("ALTER TABLE outbox ADD COLUMN text_sent INTEGER NOT NULL DEFAULT 0")

    def incident(self, key: str) -> dict | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM incidents WHERE key = ?", (key,)).fetchone()
        if row is None:
            return None
        return {
            "ok": bool(row["ok"]),
            "since": row["since"],
            "last": row["last"] or 0.0,
            "acked": bool(row["acked"]),
            "count": int(row["count"] or 0),
        }

    def save_incident(self, key: str, state: dict) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO incidents(key, ok, since, last, acked, count) VALUES(?, ?, ?, ?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    ok = excluded.ok, since = excluded.since, last = excluded.last,
                    acked = excluded.acked, count = excluded.count
                """,
                (
                    key,
                    1 if state.get("ok") else 0,
                    state.get("since"),
                    state.get("last") or 0.0,
                    1 if state.get("acked") else 0,
                    int(state.get("count") or 0),
                ),
            )

    def ack_open(self) -> int:
        with self._lock, self._connect() as conn:
            cursor = conn.execute("UPDATE incidents SET acked = 1 WHERE ok = 0 AND acked = 0")
            return int(cursor.rowcount or 0)

    def seen_attack(self, key: str) -> bool:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT 1 FROM attacks WHERE key = ?", (key,)).fetchone()
        return row is not None

    def mark_attack(self, key: str, at: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("INSERT OR IGNORE INTO attacks(key, at) VALUES(?, ?)", (key, at))

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn
