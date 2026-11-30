"""Private SQLite memory; original notes survive model and index failures."""

from __future__ import annotations

import hashlib
import json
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
        self.conn.create_function(
            "casefold", 1, lambda value: (value or "").casefold(), deterministic=True
        )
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
        self._migrate()
        if str(path) != ":memory:":
            self.path.chmod(0o600)

    def _migrate(self):
        """Add v0.2 tables without rebuilding notes, chunks or vectors."""
        version = self.conn.execute("PRAGMA user_version").fetchone()[0]
        if version > 2:
            raise RuntimeError("База создана более новой версией приложения.")
        with self.conn:
            self.conn.execute("BEGIN")
            for statement in [
                """CREATE TABLE IF NOT EXISTS source_messages(
                    id INTEGER PRIMARY KEY, chat_id INTEGER NOT NULL,
                    message_id INTEGER NOT NULL, role TEXT NOT NULL,
                    text TEXT NOT NULL, reply_to_message_id INTEGER,
                    forwarded INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL,
                    UNIQUE(chat_id,message_id,role)
                )""",
                """CREATE TABLE IF NOT EXISTS facts(
                    id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE,
                    value_json TEXT NOT NULL, scope TEXT,
                    source_message_id INTEGER NOT NULL REFERENCES source_messages(id),
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active'
                )""",
                """CREATE TABLE IF NOT EXISTS fact_versions(
                    id INTEGER PRIMARY KEY, fact_id INTEGER NOT NULL REFERENCES facts(id),
                    old_value_json TEXT, new_value_json TEXT NOT NULL,
                    old_status TEXT, new_status TEXT NOT NULL,
                    source_message_id INTEGER NOT NULL REFERENCES source_messages(id),
                    created_at TEXT NOT NULL
                )""",
                """CREATE TABLE IF NOT EXISTS action_receipts(
                    action_id TEXT PRIMARY KEY, result_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )""",
                """CREATE TABLE IF NOT EXISTS answer_traces(
                    id TEXT PRIMARY KEY, payload_json TEXT NOT NULL,
                    chat_id INTEGER NOT NULL, owner_id INTEGER NOT NULL,
                    message_id INTEGER, thread_id INTEGER, created_at TEXT NOT NULL
                )""",
            ]:
                self.conn.execute(statement)
            self.conn.execute("PRAGMA user_version=2")

    def record_message(
        self,
        chat_id,
        message_id,
        role,
        text,
        reply_to_message_id=None,
        forwarded=False,
        created_at=None,
    ):
        if role not in {"user", "assistant", "material"} or not isinstance(text, str):
            raise ValueError("Некорректное исходное сообщение.")
        with self.conn:
            self.conn.execute(
                "INSERT OR IGNORE INTO source_messages"
                "(chat_id,message_id,role,text,reply_to_message_id,forwarded,created_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (
                    chat_id,
                    message_id,
                    role,
                    text,
                    reply_to_message_id,
                    int(forwarded),
                    (created_at or datetime.now(UTC)).isoformat(),
                ),
            )
        return dict(
            self.conn.execute(
                "SELECT * FROM source_messages WHERE chat_id=? AND message_id=? AND role=?",
                (chat_id, message_id, role),
            ).fetchone()
        )

    def action_result(self, action_id):
        row = self.conn.execute(
            "SELECT result_json FROM action_receipts WHERE action_id=?", (action_id,)
        ).fetchone()
        return json.loads(row[0]) if row else None

    def record_action(self, action_id, result):
        with self.conn:
            self.conn.execute(
                "INSERT OR IGNORE INTO action_receipts VALUES(?,?,?)",
                (
                    action_id,
                    json.dumps(result, ensure_ascii=False, allow_nan=False),
                    datetime.now(UTC).isoformat(),
                ),
            )
        return self.action_result(action_id)

    @staticmethod
    def _fact(row):
        result = dict(row)
        result["value"] = json.loads(result["value_json"])
        return result

    def facts(self, query="", limit=6, include_inactive=False):
        terms = re.findall(r"[\w.-]+", query.lower())[:12]
        # Small lexical prefix search, including the original evidence before a correction.
        # Values returned below are always the current fact, never the historical value.
        terms = [term[:-2] if re.fullmatch(r"[а-яё]{6,}", term) else term for term in terms]
        clauses = [] if include_inactive else ["f.status='active'"]
        values = []
        if terms:
            clauses.append(
                "("
                + " OR ".join(
                    "(casefold(f.key) LIKE ? ESCAPE '\\' "
                    "OR casefold(f.value_json) LIKE ? ESCAPE '\\' "
                    "OR casefold(f.scope) LIKE ? ESCAPE '\\' "
                    "OR casefold(s.text) LIKE ? ESCAPE '\\' "
                    "OR EXISTS(SELECT 1 FROM fact_versions v JOIN source_messages h "
                    "ON h.id=v.source_message_id WHERE v.fact_id=f.id "
                    "AND casefold(h.text) LIKE ? ESCAPE '\\'))"
                    for _ in terms
                )
                + ")"
            )
            for term in terms:
                pattern = (
                    "%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
                )
                values.extend([pattern] * 5)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        rows = self.conn.execute(
            "SELECT f.*,s.text AS source_text,s.created_at AS source_created_at,"
            "(SELECT count(*) FROM fact_versions v WHERE v.fact_id=f.id) AS version "
            "FROM facts f JOIN source_messages s ON s.id=f.source_message_id"
            + where
            + " ORDER BY f.updated_at DESC,f.id DESC LIMIT ?",
            (*values, max(1, min(limit, 20))),
        ).fetchall()
        return [self._fact(row) for row in rows]

    def fact_keys(self, limit=30):
        return [
            row[0]
            for row in self.conn.execute(
                "SELECT key FROM facts WHERE status='active' ORDER BY updated_at DESC LIMIT ?",
                (max(1, min(limit, 30)),),
            )
        ]

    def upsert_fact(
        self,
        key,
        value,
        source_message_id,
        action_id,
        fact_id=None,
        status="active",
        scope=None,
    ):
        previous = self.action_result(action_id)
        if previous is not None:
            return previous
        key = key.strip().lower()
        if not re.fullmatch(r"[a-z][a-z0-9_.-]{0,119}", key):
            raise ValueError("Нужен однозначный ключ факта.")
        if status not in {"active", "inactive"}:
            raise ValueError("Некорректный статус факта.")
        if scope is not None and (not isinstance(scope, str) or len(scope) > 100):
            raise ValueError("Некорректная категория факта.")
        from personal_ai.web_search import contains_secret

        encoded = json.dumps(value, ensure_ascii=False, allow_nan=False)
        if (
            len(encoded) > 4000
            or contains_secret(encoded)
            or re.search(
                r"password|secret|token|api[_.-]?key|парол|секрет|токен",
                key + " " + encoded,
                re.IGNORECASE,
            )
        ):
            raise ValueError("Секреты и слишком большие значения не сохраняются как факты.")
        source = self.conn.execute(
            "SELECT * FROM source_messages WHERE id=?", (source_message_id,)
        ).fetchone()
        owner_chat = self.get_meta("owner_chat_id")
        if (
            not source
            or source["role"] != "user"
            or source["forwarded"]
            or (owner_chat and source["chat_id"] != int(owner_chat))
        ):
            raise ValueError("Факт должен опираться на сообщение владельца.")
        existing = self.conn.execute("SELECT * FROM facts WHERE key=?", (key,)).fetchone()
        if fact_id is not None:
            by_id = self.conn.execute("SELECT * FROM facts WHERE id=?", (fact_id,)).fetchone()
            if by_id is None or by_id["key"] != key or (existing and existing["id"] != fact_id):
                raise ValueError("Факт по ID и ключу не совпадает; уточните исправление.")
            existing = by_id
        if status == "inactive" and existing is None:
            raise ValueError("Факт для забывания не найден.")
        now = datetime.now(UTC).isoformat()
        with self.conn:
            if existing:
                fact_id = existing["id"]
                if status == "inactive":
                    encoded = existing["value_json"]
                self.conn.execute(
                    "UPDATE facts SET value_json=?,scope=?,source_message_id=?,"
                    "updated_at=?,status=? WHERE id=?",
                    (
                        encoded,
                        scope if scope is not None else existing["scope"],
                        source_message_id,
                        now,
                        status,
                        fact_id,
                    ),
                )
            else:
                fact_id = self.conn.execute(
                    "INSERT INTO facts(key,value_json,scope,source_message_id,created_at,"
                    "updated_at,status) VALUES(?,?,?,?,?,?,?)",
                    (key, encoded, scope, source_message_id, now, now, status),
                ).lastrowid
            self.conn.execute(
                "INSERT INTO fact_versions(fact_id,old_value_json,new_value_json,old_status,"
                "new_status,source_message_id,created_at) VALUES(?,?,?,?,?,?,?)",
                (
                    fact_id,
                    existing["value_json"] if existing else None,
                    encoded,
                    existing["status"] if existing else None,
                    status,
                    source_message_id,
                    now,
                ),
            )
            result = {
                "success": True,
                "id": fact_id,
                "key": key,
                "value": json.loads(encoded),
                "status": status,
                "source_message_id": source_message_id,
                "source_text": source["text"],
                "source_created_at": source["created_at"],
                "updated_at": now,
            }
            self.conn.execute(
                "INSERT INTO action_receipts VALUES(?,?,?)",
                (action_id, json.dumps(result, ensure_ascii=False), now),
            )
        return result

    def fact_history(self, fact_id):
        rows = self.conn.execute(
            "SELECT v.*,s.text AS source_text,s.created_at AS source_created_at "
            "FROM fact_versions v JOIN source_messages s ON s.id=v.source_message_id "
            "WHERE v.fact_id=? ORDER BY v.id",
            (fact_id,),
        ).fetchall()
        return [
            dict(row)
            | {
                "old_value": json.loads(row["old_value_json"]) if row["old_value_json"] else None,
                "new_value": json.loads(row["new_value_json"]),
            }
            for row in rows
        ]

    def save_trace(self, trace_id, payload, chat_id, owner_id, thread_id=None):
        with self.conn:
            self.conn.execute(
                "INSERT OR IGNORE INTO answer_traces"
                "(id,payload_json,chat_id,owner_id,thread_id,created_at) VALUES(?,?,?,?,?,?)",
                (
                    trace_id,
                    json.dumps(payload, ensure_ascii=False, allow_nan=False),
                    chat_id,
                    owner_id,
                    thread_id,
                    datetime.now(UTC).isoformat(),
                ),
            )
            self.conn.execute(
                "DELETE FROM answer_traces WHERE rowid NOT IN "
                "(SELECT rowid FROM answer_traces ORDER BY rowid DESC LIMIT 100)"
            )

    def bind_trace(self, trace_id, message_id):
        with self.conn:
            cursor = self.conn.execute(
                "UPDATE answer_traces SET message_id=? WHERE id=? "
                "AND (message_id IS NULL OR message_id=?)",
                (message_id, trace_id, message_id),
            )
        return bool(cursor.rowcount)

    def get_trace(self, trace_id, chat_id, owner_id, message_id):
        row = self.conn.execute(
            "SELECT payload_json FROM answer_traces WHERE id=? AND chat_id=? "
            "AND owner_id=? AND message_id=?",
            (trace_id, chat_id, owner_id, message_id),
        ).fetchone()
        return json.loads(row[0]) if row else None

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
