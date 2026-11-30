import asyncio
import re
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo


def utc_text(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="seconds")


def parse_reminder(text: str, timezone: str, now: datetime | None = None):
    """Однозначные сроки без LLM. Возвращает (aware datetime, текст)."""
    zone = ZoneInfo(timezone)
    now = (now or datetime.now(UTC)).astimezone(zone)
    relative = re.fullmatch(
        r"через\s+(\d+)\s+(секунд\w*|минут\w*|час\w*|день|дня|дней)\s+(.+)",
        text.strip(),
        re.IGNORECASE | re.DOTALL,
    )
    if relative:
        count, unit, body = relative.groups()
        multiplier = (
            1
            if unit.lower().startswith("секунд")
            else (
                60
                if unit.lower().startswith("минут")
                else (3600 if unit.lower().startswith("час") else 86400)
            )
        )
        seconds = int(count) * multiplier
        if not 1 <= seconds <= 366 * 86400:
            raise ValueError("Укажите срок от 1 секунды до 366 дней.")
        return now.astimezone(UTC) + timedelta(seconds=seconds), body.strip()
    match = re.fullmatch(
        r"(\d{4}-\d{2}-\d{2}|сегодня|завтра)\s+(?:в\s+)?(\d{1,2}:\d{2})\s+(.+)",
        text.strip(),
        re.IGNORECASE | re.DOTALL,
    )
    if not match:
        raise ValueError(
            "Нужны дата и время: /remind завтра в 10:00 позвонить; "
            "/remind 2026-12-01 10:00 позвонить; /remind через 5 минут чай."
        )
    day, clock, body = match.groups()
    if day.lower() in {"сегодня", "завтра"}:
        day = (now + timedelta(days=day.lower() == "завтра")).date().isoformat()
    try:
        naive = datetime.strptime(f"{day} {clock}", "%Y-%m-%d %H:%M")
        due = naive.replace(tzinfo=zone)
        # Не угадывать час при переводе часов в других часовых поясах.
        if due.utcoffset() != due.replace(fold=1).utcoffset():
            raise ValueError
        if due.astimezone(UTC).astimezone(zone).replace(tzinfo=None) != naive:
            raise ValueError
        if due <= now:
            raise ValueError
    except ValueError as exc:
        raise ValueError(
            "Дата должна быть будущей и время однозначным в вашем часовом поясе."
        ) from exc
    return due, body.strip()


class Scheduler:
    def __init__(self, storage, sender, timezone="Europe/Moscow"):
        self.storage = storage
        self.conn = storage.conn
        self.sender = sender
        self.zone = ZoneInfo(timezone)
        self.conn.execute("""CREATE TABLE IF NOT EXISTS reminders (
            id INTEGER PRIMARY KEY, chat_id INTEGER NOT NULL, thread_id INTEGER,
            text TEXT NOT NULL, due_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
            recurring INTEGER NOT NULL DEFAULT 0, clock TEXT,
            attempts INTEGER NOT NULL DEFAULT 0, next_attempt TEXT,
            source_key TEXT UNIQUE
        )""")
        self.conn.commit()

    def create(self, chat_id, text, due, thread_id=None, source_key=None):
        if not text.strip() or len(text) > 3000 or due.tzinfo is None:
            raise ValueError("Некорректный текст или время напоминания.")
        cursor = self.conn.execute(
            "INSERT OR IGNORE INTO reminders(chat_id,thread_id,text,due_at,source_key) "
            "VALUES(?,?,?,?,?)",
            (chat_id, thread_id, text, utc_text(due), source_key),
        )
        self.conn.commit()
        if cursor.rowcount:
            return cursor.lastrowid
        return self.conn.execute(
            "SELECT id FROM reminders WHERE source_key=?",
            (source_key,),
        ).fetchone()[0]

    def cancel(self, reminder_id, chat_id):
        cursor = self.conn.execute(
            "UPDATE reminders SET status='cancelled' WHERE id=? AND chat_id=? AND status='pending'",
            (reminder_id, chat_id),
        )
        self.conn.commit()
        return bool(cursor.rowcount)

    def pending(self, chat_id):
        return self.conn.execute(
            "SELECT id,text,due_at,recurring FROM reminders WHERE chat_id=? "
            "AND status='pending' ORDER BY due_at LIMIT 30",
            (chat_id,),
        ).fetchall()

    def next_daily(self, clock, now):
        hour, minute = map(int, clock.split(":"))
        if not 0 <= hour <= 23 or not 0 <= minute <= 59:
            raise ValueError("Ожидается время HH:MM.")
        local = now.astimezone(self.zone)
        due = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if due <= local:
            due += timedelta(days=1)
        return due

    def checkin(self, chat_id, clock=None, thread_id=None, now=None):
        if clock is None:
            self.conn.execute("UPDATE reminders SET status='cancelled' WHERE source_key='checkin'")
        else:
            if not re.fullmatch(r"\d{2}:\d{2}", clock):
                raise ValueError("Ожидается время HH:MM.")
            due = self.next_daily(clock, now or datetime.now(UTC))
            self.conn.execute(
                """INSERT INTO reminders
                (chat_id,thread_id,text,due_at,recurring,clock,source_key)
                VALUES(?,?,?,?,1,?,'checkin') ON CONFLICT(source_key) DO UPDATE SET
                chat_id=excluded.chat_id,thread_id=excluded.thread_id,due_at=excluded.due_at,
                clock=excluded.clock,status='pending',attempts=0,next_attempt=NULL""",
                (
                    chat_id,
                    thread_id,
                    "Как дела? Что сейчас важно и какой следующий шаг?",
                    utc_text(due),
                    clock,
                ),
            )
        self.conn.commit()

    async def tick(self, now=None):
        now = now or datetime.now(UTC)
        owner_chat = self.storage.get_meta("owner_chat_id")
        if not owner_chat:
            return
        rows = self.conn.execute(
            "SELECT * FROM reminders WHERE status='pending' AND due_at<=? "
            "AND (next_attempt IS NULL OR next_attempt<=?) ORDER BY due_at LIMIT 20",
            (utc_text(now), utc_text(now)),
        ).fetchall()
        for row in rows:
            # Пока отправлялась предыдущая запись, владелец мог отменить следующую.
            row = self.conn.execute(
                "SELECT * FROM reminders WHERE id=? AND status='pending' AND due_at<=? "
                "AND (next_attempt IS NULL OR next_attempt<=?)",
                (row["id"], utc_text(now), utc_text(now)),
            ).fetchone()
            if row is None or row["chat_id"] != int(owner_chat):
                continue
            due = datetime.fromisoformat(row["due_at"])
            delayed = (now - due).total_seconds() > 60
            prefix = "Check-in" if row["recurring"] else f"Напоминание #{row['id']}"
            if delayed:
                prefix += " (с задержкой)"
            try:
                await self.sender(
                    row["chat_id"],
                    f"{prefix}: {row['text']}",
                    row["thread_id"],
                )
            except Exception:
                attempts = row["attempts"] + 1
                if attempts < 3:
                    self.conn.execute(
                        "UPDATE reminders SET attempts=?,next_attempt=? WHERE id=?",
                        (attempts, utc_text(now + timedelta(seconds=30 * 2**attempts)), row["id"]),
                    )
                elif row["recurring"]:
                    self._reschedule(row, now)
                else:
                    self.conn.execute(
                        "UPDATE reminders SET attempts=?,status='failed' WHERE id=?",
                        (attempts, row["id"]),
                    )
            else:
                if row["recurring"]:
                    self._reschedule(row, now)
                else:
                    self.conn.execute("UPDATE reminders SET status='sent' WHERE id=?", (row["id"],))
            self.conn.commit()

    def _reschedule(self, row, now):
        self.conn.execute(
            "UPDATE reminders SET due_at=?,attempts=0,next_attempt=NULL WHERE id=?",
            (utc_text(self.next_daily(row["clock"], now)), row["id"]),
        )

    async def run(self, stop: asyncio.Event):
        while not stop.is_set():
            await self.tick()
            try:
                await asyncio.wait_for(stop.wait(), timeout=1)
            except TimeoutError:
                pass
