import asyncio
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from personal_ai.retrieval import Retrieval
from personal_ai.scheduler import Scheduler
from personal_ai.storage import Storage


def test_additive_migration_fact_correction_history_and_atomic_receipts(tmp_path):
    path = tmp_path / "memory.db"
    db = Storage(path)
    note, _ = db.save_note(42, 1, "Старая заметка")
    db.set_meta("owner_chat_id", "42")
    scheduler = Scheduler(db, None)
    reminder = scheduler.create(42, "старое напоминание", datetime(2027, 1, 1, tzinfo=UTC))
    # Represent the previous schema: existing notes/index/owner/reminders remain intact.
    db.conn.executescript("""
        DROP TABLE fact_versions; DROP TABLE facts; DROP TABLE source_messages;
        DROP TABLE action_receipts; DROP TABLE answer_traces; PRAGMA user_version=0;
    """)
    db.close()
    db = Storage(path)
    assert db.conn.execute("PRAGMA user_version").fetchone()[0] == 2
    assert db.history()[0]["id"] == note and db.get_meta("owner_chat_id") == "42"
    assert Scheduler(db, None).get(reminder, 42)["status"] == "pending"
    first_source = db.record_message(
        42, 2, "user", "Сегодня сходил на тренировку, осталось 5 занятий"
    )
    first = db.upsert_fact("fitness.sessions_remaining", 5, first_source["id"], "a1")
    correction = db.record_message(42, 3, "user", "Я ошибся, осталось 4")
    changed = db.upsert_fact(
        "fitness.sessions_remaining", 4, correction["id"], "a2", fact_id=first["id"]
    )
    assert db.upsert_fact("fitness.sessions_remaining", 99, correction["id"], "a2") == changed
    current = db.facts("Сколько осталось тренировок?")[0]
    assert current["value"] == 4 and current["source_text"] == correction["text"]
    history = db.fact_history(first["id"])
    assert [(v["old_value"], v["new_value"]) for v in history] == [(None, 5), (5, 4)]
    assert db.fact_keys() == ["fitness.sessions_remaining"]
    with pytest.raises(ValueError, match="ID"):
        db.upsert_fact("fitness.other", 1, correction["id"], "bad-id", fact_id=first["id"])
    db.conn.execute("""CREATE TRIGGER fail_receipt BEFORE INSERT ON action_receipts
        WHEN NEW.action_id='failed' BEGIN SELECT RAISE(ABORT,'receipt failed'); END""")
    db.conn.commit()
    with pytest.raises(sqlite3.IntegrityError):
        db.upsert_fact("fitness.other", 2, correction["id"], "failed")
    assert not db.facts("fitness.other")
    db.upsert_fact(
        "fitness.sessions_remaining", None, correction["id"], "forget", status="inactive"
    )
    assert not db.facts("fitness.sessions_remaining")
    assert db.facts("fitness.sessions_remaining", include_inactive=True)[0]["value"] == 4
    assert db.record_message(42, 3, "user", "дубль")["text"] == correction["text"]
    db.close()


def test_fact_provenance_secret_rejection_and_trace_binding_retention(tmp_path):
    db = Storage(tmp_path / "memory.db")
    db.set_meta("owner_chat_id", "42")
    for number, role, forwarded, chat in [
        (1, "assistant", False, 42),
        (2, "user", True, 42),
        (3, "user", False, 9),
    ]:
        source = db.record_message(chat, number, role, "Осталось 9", forwarded=forwarded)
        with pytest.raises(ValueError, match="владельца"):
            db.upsert_fact("fitness.sessions_remaining", 9, source["id"], f"bad-{number}")
    source = db.record_message(42, 4, "user", "Личное сообщение")
    with pytest.raises(ValueError, match="Секреты"):
        db.upsert_fact("account.password", "hidden", source["id"], "secret")
    for i in range(101):
        db.save_trace(
            str(i), {"text": f"answer {i}", "sources": [{"text": "exact <chunk>"}]}, 42, 42, 7
        )
        assert db.bind_trace(str(i), i + 1000)
    assert db.get_trace("0", 42, 42, 1000) is None
    assert db.get_trace("100", 42, 9, 1100) is None
    assert db.get_trace("100", 9, 42, 1100) is None
    assert db.get_trace("100", 42, 42, 1099) is None
    assert db.get_trace("100", 42, 42, 1100)["sources"][0]["text"] == "exact <chunk>"
    db.save_trace("100", {"text": "mutated"}, 42, 42)
    assert not db.bind_trace("100", 1200)
    assert db.get_trace("100", 42, 42, 1100)["text"] == "answer 100"
    db.close()


async def test_weekly_restart_deduplication_and_nonblocking_optional_review(tmp_path):
    path = tmp_path / "memory.db"
    db = Storage(path)
    db.set_meta("owner_chat_id", "42")
    now = datetime(2026, 11, 30, 12, tzinfo=UTC)
    scheduler = Scheduler(db, None)
    weekly = scheduler.create_recurring(
        42, "Как тренировки?", "18:00", "weekly", 6, 7, "weekly", now
    )
    assert scheduler.create_recurring(42, "дубль", "18:00", "weekly", 6, 7, "weekly", now) == weekly
    row = scheduler.get(weekly, 42)
    assert row["due_at"] == "2026-12-06T15:00:00+00:00" and row["period"] == "weekly"
    assert scheduler.get(weekly, 9) is None and not scheduler.cancel(weekly, 9)
    utc_weekly = scheduler.create_recurring(
        42, "UTC schedule", "18:00", "weekly", 6, now=now, timezone="UTC"
    )
    assert scheduler.get(utc_weekly, 42)["due_at"] == "2026-12-06T18:00:00+00:00"
    assert scheduler.get(utc_weekly, 42)["timezone"] == "UTC"
    assert scheduler.cancel(utc_weekly, 42)
    with pytest.raises(ValueError, match="часовой пояс"):
        scheduler.create_recurring(42, "bad zone", "18:00", timezone="Nowhere/Unknown")
    with pytest.raises(ValueError):
        scheduler.create_recurring(42, "нет часа", "", "weekly", 6)
    with pytest.raises(ValueError, match="переводе часов"):
        Scheduler(db, None, "Europe/Berlin").next_occurrence(
            "02:30", "weekly", 6, datetime(2027, 3, 27, 12, tzinfo=UTC)
        )
    db.close()
    db = Storage(path)
    sent = []

    async def sender(chat, text, thread):
        sent.append((chat, text, thread))

    review_release = asyncio.Event()
    reviewed = []

    async def reviewer(when):
        reviewed.append(when)
        await review_release.wait()
        return None

    scheduler = Scheduler(db, sender, reviewer=reviewer)
    due = datetime(2026, 12, 6, 15, tzinfo=UTC)
    scheduler.checkin(42, "09:00", now=due - timedelta(days=1))
    await scheduler.tick(due)
    await asyncio.sleep(0)
    assert sent == [(42, "Напоминание: Как тренировки?", 7)]
    assert scheduler.get(weekly, 42)["due_at"] == "2026-12-13T15:00:00+00:00"
    review_release.set()
    await asyncio.gather(*scheduler.review_tasks)
    await scheduler.tick(due)
    assert len(reviewed) == 1 and len(sent) == 1
    db.close()


async def test_retrieval_exact_later_chunk_real_metrics_and_fast_fallback(tmp_path):
    class Embeddings:
        signature = "v02-test"
        slow = False

        async def embed(self, texts, query=False):
            if query and self.slow:
                await asyncio.sleep(10)
            return [[1.0, 0.0] for _ in texts]

    db = Storage(tmp_path / "memory.db")
    text = "начало " * 250 + "\nУникальныймаркер — точный фрагмент в конце заметки."
    note, _ = db.save_note(42, 1, text)
    embeddings = Embeddings()
    retrieval = Retrieval(db, embeddings)
    await retrieval.index_pending()
    hit = (await retrieval.search("Уникальныймаркер", limit=1))[0]
    chunk = db.conn.execute("SELECT * FROM chunks WHERE id=?", (hit.chunk_id,)).fetchone()
    assert hit.note_id == note and chunk["position"] > 0
    assert hit.text == chunk["text"] and "Уникальныймаркер" in hit.text
    assert hit.bm25_rank == 1 and hit.vector_rank is not None
    assert hit.cosine_distance is not None and hit.rrf_score > 0
    assert retrieval.last_search["candidate_count"] >= retrieval.last_search["result_count"] == 1
    embeddings.slow = True
    retrieval.query_timeout = 0.01
    hits = await asyncio.wait_for(retrieval.search("Уникальныймаркер", limit=1), timeout=0.2)
    assert hits[0].text == chunk["text"] and hits[0].vector_rank is None
    assert hits[0].cosine_distance is None and retrieval.last_search["mode"] == "fts"
    db.close()
