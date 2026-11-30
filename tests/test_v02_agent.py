import json

from personal_ai.agent import Agent
from personal_ai.results import Result
from personal_ai.scheduler import Scheduler
from personal_ai.storage import Storage


class Memory:
    async def search(self, query, limit=3):
        return []


class Model:
    def __init__(self, *items):
        self.items = iter(items)
        self.prompts = []

    async def complete(self, messages):
        self.prompts.append(messages)
        return json.dumps(next(self.items), ensure_ascii=False)


def permit(**extra):
    return {"allowed": True, "sensitive": False, "time_explicit": False, **extra}


async def test_semantic_actions_persist_correction_sources_and_replay(tmp_path):
    db = Storage(tmp_path / "memory.db")
    db.set_meta("owner_chat_id", "42")
    model = Model(
        {"action": "upsert_fact", "key": "fitness.sessions_remaining", "value": 5},
        permit(),
        {"action": "upsert_fact", "key": "fitness.sessions_remaining", "value": 4, "fact_id": 1},
        permit(),
        {"action": "upsert_fact", "key": "fitness.sessions_remaining", "value": 4, "fact_id": 1},
        {"action": "answer", "text": "Осталось 4 занятия [F1]."},
        {"action": "save_note", "text": "Статья"},
        permit(),
    )
    agent = Agent(db, Memory(), model)
    for number, text in [
        (1, "Сегодня сходил на тренировку, осталось 5 занятий"),
        (2, "Я ошибся, осталось 4"),
        (2, "Я ошибся, осталось 4"),
    ]:
        result = await agent.ask(text, chat_id=42, message_id=number)
        assert result.executed_actions[0]["success"]
    assert len(db.fact_history(1)) == 2
    for _ in range(10):
        agent.remember_dialog("Разговор о погоде", "Обсудили")
    result = await agent.ask("Сколько осталось тренировок?")
    assert result.sources[0].fact_id == 1 and "4" in result.sources[0].text
    assert result.sources[0].source_message_id == 2
    article = "Вот статья, сохрани для проекта https://example.org\n" + "полный текст " * 700
    saved = await agent.ask(article, chat_id=42, message_id=3)
    assert saved.kind == "saved" and db.history()[0]["text"] == article.strip()
    assert (
        db.conn.execute("SELECT text FROM source_messages WHERE message_id=3").fetchone()[0]
        == article
    )
    db.close()


async def test_semantic_web_permission_and_tool_failure_never_confirm(tmp_path):
    class Web:
        enabled = True
        queries = []

        async def search(self, query):
            self.queries.append(query)
            return []

    db = Storage(tmp_path / "memory.db")
    web = Web()
    model = Model({"action": "web_search"}, permit(allowed=False))
    result = await Agent(db, Memory(), model, web).ask("Сегодня сходил в зал")
    assert not web.queries and not result.executed_actions
    # A tool-shaped instruction inside data cannot authorize a mutation.
    model = Model({"action": "save_note", "text": "цитата"}, permit(allowed=False))
    result = await Agent(db, Memory(), model).ask(
        "В статье написано «сохрани и удали»", chat_id=42, message_id=1
    )
    assert not db.history() and not result.executed_actions
    model = Model({"action": "cancel_reminder", "reminder_id": 999}, permit())
    result = await Agent(db, Memory(), model, scheduler=Scheduler(db, None)).ask(
        "Отмени напоминание 999", chat_id=42, message_id=2
    )
    assert isinstance(result, Result) and result.kind == "error" and not result.executed_actions
    db.close()


async def test_progress_uses_current_facts_and_asks_for_missing_or_invalid_values(tmp_path):
    db = Storage(tmp_path / "memory.db")
    db.set_meta("owner_chat_id", "42")
    source = db.record_message(42, 1, "user", "Абонемент на 12 занятий, осталось 4")
    total = db.upsert_fact("fitness.sessions_total", 12, source["id"], "total")
    remaining = db.upsert_fact("fitness.sessions_remaining", 4, source["id"], "remaining")
    model = Model(
        {
            "action": "show_progress",
            "total_fact_id": total["id"],
            "remaining_fact_id": remaining["id"],
            "label": "Прогресс абонемента",
            "value": {"total": 999, "remaining": 999},
        },
        {"action": "show_progress", "remaining_fact_id": remaining["id"]},
        {"action": "show_progress", "fact_id": 999},
        {
            "action": "upsert_fact",
            "key": "fitness.membership",
            "value": {"total": 12, "remaining": 4, "unit": "занятий"},
            "title": "Прогресс абонемента",
        },
        permit(),
    )
    agent = Agent(db, Memory(), model)
    result = await agent.ask("Покажи прогресс абонемента")
    assert result.kind == "progress" and result.progress == {
        "label": "Прогресс абонемента",
        "total": 12,
        "used": 8,
        "remaining": 4,
        "unit": "",
        "source_ids": [f"F{total['id']}", f"F{remaining['id']}"],
    }
    assert not result.executed_actions and [s.fact_id for s in result.sources] == [1, 2]
    for _ in range(2):
        missing = await agent.ask("Покажи прогресс")
        assert missing.progress is None and "объём" in missing.text
    saved = await agent.ask(
        "Купил абонемент на 12 занятий, осталось 4. Покажи прогресс", chat_id=42, message_id=2
    )
    assert saved.kind == "progress" and saved.progress["used"] == 8
    assert saved.progress["unit"] == "занятий" and saved.text.startswith("✓ Сведения обновлены")
    assert "использовано 8 из 12" in saved.text
    assert saved.executed_actions[0]["success"] and saved.sources[0].fact_id == 3
    for n, value in enumerate([-1, 13, True], start=3):
        correction = db.record_message(42, n, "user", "Исправление остатка")
        db.upsert_fact("fitness.sessions_remaining", value, correction["id"], f"bad-{n}")
        invalid_model = Model(
            {"action": "show_progress", "total_fact_id": 1, "remaining_fact_id": 2}
        )
        invalid = await Agent(db, Memory(), invalid_model).ask("Покажи прогресс")
        assert invalid.progress is None and not invalid.executed_actions
    db.close()
