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
    def __init__(self, storage, sender, timezone="Europe/Moscow", reviewer=None):
        self.storage = storage
        self.conn = storage.conn
        self.sender = sender
        self.zone = ZoneInfo(timezone)
        self.reviewer = reviewer
        self.review_tasks = set()
        self.conn.execute("""CREATE TABLE IF NOT EXISTS reminders (
            id INTEGER PRIMARY KEY, chat_id INTEGER NOT NULL, thread_id INTEGER,
            text TEXT NOT NULL, due_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
            recurring INTEGER NOT NULL DEFAULT 0, clock TEXT,
            attempts INTEGER NOT NULL DEFAULT 0, next_attempt TEXT,
            source_key TEXT UNIQUE
        )""")
        columns = {row["name"] for row in self.conn.execute("PRAGMA table_info(reminders)")}
        for name, declaration in {
            "period": "TEXT",
            "weekday": "INTEGER",
            "timezone": "TEXT",
        }.items():
            if name not in columns:
                self.conn.execute(f"ALTER TABLE reminders ADD COLUMN {name} {declaration}")
        self.conn.execute(
            "UPDATE reminders SET period='daily' WHERE recurring=1 AND period IS NULL"
        )
        self.conn.execute(
            "UPDATE reminders SET timezone=? WHERE timezone IS NULL",
            (timezone,),
        )
        self.conn.commit()

    def _zone(self, timezone):
        try:
            return ZoneInfo(timezone) if timezone else self.zone
        except (KeyError, ValueError, TypeError):
            raise ValueError(
                "Неизвестный часовой пояс; укажите, например, Europe/Moscow."
            ) from None

    def create(self, chat_id, text, due, thread_id=None, source_key=None, timezone=None):
        zone = self._zone(timezone)
        if not text.strip() or len(text) > 3000 or due.tzinfo is None:
            raise ValueError("Некорректный текст или время напоминания.")
        cursor = self.conn.execute(
            "INSERT OR IGNORE INTO reminders(chat_id,thread_id,text,due_at,source_key,timezone) "
            "VALUES(?,?,?,?,?,?)",
            (chat_id, thread_id, text, utc_text(due), source_key, zone.key),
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
            "SELECT id,text,due_at,recurring,period,weekday,clock,timezone "
            "FROM reminders WHERE chat_id=? "
            "AND status='pending' ORDER BY due_at LIMIT 30",
            (chat_id,),
        ).fetchall()

    def get(self, reminder_id, chat_id):
        row = self.conn.execute(
            "SELECT * FROM reminders WHERE id=? AND chat_id=?",
            (reminder_id, chat_id),
        ).fetchone()
        return dict(row) if row else None

    def next_occurrence(self, clock, period, weekday, now, timezone=None):
        if not isinstance(clock, str) or not re.fullmatch(r"\d{2}:\d{2}", clock):
            raise ValueError("Нужно точное время HH:MM.")
        hour, minute = map(int, clock.split(":"))
        if not 0 <= hour <= 23 or not 0 <= minute <= 59:
            raise ValueError("Ожидается время HH:MM.")
        if period not in {"daily", "weekly"}:
            raise ValueError("Допустим ежедневный или еженедельный повтор.")
        if period == "weekly" and (type(weekday) is not int or not 0 <= weekday <= 6):
            raise ValueError("Нужно указать день недели: 0 — понедельник, 6 — воскресенье.")
        if period == "daily" and weekday is not None:
            raise ValueError("Для ежедневного повтора день недели не нужен.")
        zone = self._zone(timezone)
        local = now.astimezone(zone)
        day = local.date()
        if period == "weekly":
            day += timedelta(days=(weekday - local.weekday()) % 7)
        naive = datetime.combine(day, datetime.min.time()).replace(hour=hour, minute=minute)
        due = naive.replace(tzinfo=zone)
        if due <= local:
            naive += timedelta(days=7 if period == "weekly" else 1)
            due = naive.replace(tzinfo=zone)
        if (
            due.utcoffset() != due.replace(fold=1).utcoffset()
            or due.astimezone(UTC).astimezone(zone).replace(tzinfo=None) != naive
        ):
            raise ValueError("Это время неоднозначно при переводе часов; выберите другой час.")
        return due

    def create_recurring(
        self,
        chat_id,
        text,
        clock,
        period="daily",
        weekday=None,
        thread_id=None,
        source_key=None,
        now=None,
        timezone=None,
    ):
        zone = self._zone(timezone)
        due = self.next_occurrence(clock, period, weekday, now or datetime.now(UTC), zone.key)
        if not isinstance(text, str) or not text.strip() or len(text) > 3000:
            raise ValueError("Некорректный текст напоминания.")
        with self.conn:
            cursor = self.conn.execute(
                "INSERT OR IGNORE INTO reminders"
                "(chat_id,thread_id,text,due_at,recurring,clock,source_key,"
                "period,weekday,timezone) "
                "VALUES(?,?,?,?,1,?,?,?,?,?)",
                (
                    chat_id,
                    thread_id,
                    text.strip(),
                    utc_text(due),
                    clock,
                    source_key,
                    period,
                    weekday,
                    zone.key,
                ),
            )
        if cursor.rowcount:
            return cursor.lastrowid
        row = self.conn.execute(
            "SELECT id FROM reminders WHERE source_key=? AND chat_id=?",
            (source_key, chat_id),
        ).fetchone()
        if row is None:
            raise ValueError("Не удалось создать напоминание.")
        return row[0]

    def next_daily(self, clock, now):
        return self.next_occurrence(clock, "daily", None, now)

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
            self.conn.execute(
                "UPDATE reminders SET period='daily',weekday=NULL,timezone=? "
                "WHERE source_key='checkin'",
                (self.zone.key,),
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
            if self.reviewer is not None and row["source_key"] == "checkin":
                local_date = now.astimezone(self.zone).date().isoformat()
                already_reviewed = self.storage.get_meta("review_last_date") == local_date
                # Reserve before spawning: repeated ticks/restarts cannot run twice that day.
                self.storage.set_meta("review_last_date", local_date)
                self._reschedule(row, now)
                self.conn.commit()
                if not already_reviewed:
                    task = asyncio.create_task(self._review_then_send(dict(row), now))
                    self.review_tasks.add(task)
                    task.add_done_callback(self.review_tasks.discard)
                continue
            due = datetime.fromisoformat(row["due_at"])
            delayed = (now - due).total_seconds() > 60
            prefix = "Check-in" if row["source_key"] == "checkin" else "Напоминание"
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
        # A previously valid recurring hour can later fall into a DST transition.
        # Skip that occurrence instead of guessing a fold or stopping all reminders.
        probe = now
        for _ in range(8):
            try:
                due = self.next_occurrence(
                    row["clock"],
                    row["period"] or "daily",
                    row["weekday"],
                    probe,
                    row["timezone"] or self.zone.key,
                )
                break
            except ValueError:
                probe += timedelta(days=1)
        else:
            self.conn.execute("UPDATE reminders SET status='failed' WHERE id=?", (row["id"],))
            return
        self.conn.execute(
            "UPDATE reminders SET due_at=?,attempts=0,next_attempt=NULL WHERE id=?",
            (utc_text(due), row["id"]),
        )

    async def _review_then_send(self, row, now):
        try:
            text = await asyncio.wait_for(self.reviewer(now), timeout=10)
            current = self.get(row["id"], row["chat_id"])
            if (
                text
                and isinstance(text, str)
                and current
                and current["status"] == "pending"
                and str(row["chat_id"]) == self.storage.get_meta("owner_chat_id")
            ):
                await self.sender(row["chat_id"], text[:3000], row["thread_id"])
        except Exception:
            # Optional review failure never blocks normal reminder delivery.
            pass

    async def run(self, stop: asyncio.Event):
        try:
            while not stop.is_set():
                await self.tick()
                try:
                    await asyncio.wait_for(stop.wait(), timeout=1)
                except TimeoutError:
                    pass
        finally:
            for task in self.review_tasks:
                task.cancel()
            await asyncio.gather(*self.review_tasks, return_exceptions=True)
