"""Private SQLite memory; original notes survive model and index failures."""

from __future__ import annotations

import hashlib
import re
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import sqlite_vec


def chunks(text: str, size: int = 1400, overlap: int = 180) -> list[str]:
    result = []
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            boundary = text.rfind(" ", start + size // 2, end)
            if boundary > start:
                end = boundary
        result.append(text[start:end].strip())
        if end == len(text):
            break
        start = end - overlap
    return [part for part in result if part]


class Storage:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path))
        self.conn.row_factory = sqlite3.Row
        try:
            self.conn.enable_load_extension(True)
            sqlite_vec.load(self.conn)
        except (AttributeError, sqlite3.Error) as exc:
            self.conn.close()
            raise RuntimeError(
                "Python/SQLite не загружает sqlite-vec. Нужен Python с SQLite extensions "
                "(например uv Python 3.12 или Homebrew Python)."
            ) from exc
        finally:
            try:
                self.conn.enable_load_extension(False)
            except (AttributeError, sqlite3.Error):
                pass
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.conn.executescript("""
            CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS notes(
                id INTEGER PRIMARY KEY,
                chat_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                text TEXT NOT NULL,
                forwarded INTEGER NOT NULL DEFAULT 0,
                reply_to_note_id INTEGER REFERENCES notes(id),
                created_at TEXT NOT NULL,
                url TEXT,
                UNIQUE(chat_id,message_id)
            );
            CREATE TABLE IF NOT EXISTS chunks(
                id INTEGER PRIMARY KEY,
                note_id INTEGER NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
                position INTEGER NOT NULL,
                text TEXT NOT NULL,
                text_hash TEXT NOT NULL,
                indexed_hash TEXT,
                index_status TEXT NOT NULL DEFAULT 'pending',
                UNIQUE(note_id,position)
            );
            CREATE TABLE IF NOT EXISTS recent_documents(
                id INTEGER PRIMARY KEY,
                chat_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                text TEXT NOT NULL,
                truncated INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                UNIQUE(chat_id,message_id)
            );
            CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
                text, tokenize='unicode61'
            );
        """)
        if str(path) != ":memory:":
            self.path.chmod(0o600)

    def close(self) -> None:
        self.conn.close()

    def get_meta(self, key: str) -> str | None:
        row = self.conn.execute("SELECT value FROM metadata WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO metadata VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )

    def save_note(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        reply_to_message_id: int | None = None,
        forwarded: bool = False,
    ) -> tuple[int, bool]:
        existing = self.conn.execute(
            "SELECT id FROM notes WHERE chat_id=? AND message_id=?", (chat_id, message_id)
        ).fetchone()
        if existing:
            return existing[0], False
        text = text.strip()
        if not text:
            raise ValueError("Пустая заметка")
        parent = self.conn.execute(
            "SELECT id FROM notes WHERE chat_id=? AND message_id=?",
            (chat_id, reply_to_message_id),
        ).fetchone()
        url = re.search(r"https?://[^\s<>]+", text)
        with self.conn:
            cursor = self.conn.execute(
                "INSERT INTO notes(chat_id,message_id,text,forwarded,reply_to_note_id,"
                "created_at,url) VALUES(?,?,?,?,?,?,?)",
                (
                    chat_id,
                    message_id,
                    text,
                    int(forwarded),
                    parent[0] if parent else None,
                    datetime.now(UTC).isoformat(),
                    url.group(0).rstrip(".,;)") if url else None,
                ),
            )
            note_id = cursor.lastrowid
            for position, part in enumerate(chunks(text)):
                chunk = self.conn.execute(
                    "INSERT INTO chunks(note_id,position,text,text_hash) VALUES(?,?,?,?)",
                    (note_id, position, part, hashlib.sha256(part.encode()).hexdigest()),
                )
                self.conn.execute(
                    "INSERT INTO chunks_fts(rowid,text) VALUES(?,?)", (chunk.lastrowid, part)
                )
        return note_id, True

    def history(self, limit: int = 6) -> list[dict]:
        rows = self.conn.execute(
            "SELECT id,text,created_at,forwarded,reply_to_note_id,url FROM notes "
            "ORDER BY id DESC LIMIT ?",
            (max(0, min(limit, 20)),),
        ).fetchall()
        return [dict(row) for row in reversed(rows)]

    def cache_document(self, chat_id, message_id, name, text, truncated=False):
        """Последние три документа — контекст диалога, отдельно от индекса заметок."""
        with self.conn:
            self.conn.execute(
                "INSERT OR IGNORE INTO recent_documents"
                "(chat_id,message_id,name,text,truncated,created_at) VALUES(?,?,?,?,?,?)",
                (
                    chat_id,
                    message_id,
                    name[:180],
                    text[:120000],
                    int(truncated),
                    datetime.now(UTC).isoformat(),
                ),
            )
            self.conn.execute(
                "DELETE FROM recent_documents WHERE chat_id=? AND id NOT IN "
                "(SELECT id FROM recent_documents WHERE chat_id=? ORDER BY id DESC LIMIT 3)",
                (chat_id, chat_id),
            )
        return self.get_document(chat_id, message_id)

    def get_document(self, chat_id, message_id=None):
        if message_id is None:
            row = self.conn.execute(
                "SELECT * FROM recent_documents WHERE chat_id=? ORDER BY id DESC LIMIT 1",
                (chat_id,),
            ).fetchone()
        else:
            row = self.conn.execute(
                "SELECT * FROM recent_documents WHERE chat_id=? AND message_id=?",
                (chat_id, message_id),
            ).fetchone()
        return dict(row) if row else None
