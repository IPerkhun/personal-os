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


async def test_components_use_current_evidence_and_keep_existing_write_authorization(tmp_path):
    db = Storage(tmp_path / "memory.db")
    db.set_meta("owner_chat_id", "42")
    source = db.record_message(42, 1, "user", "Прогресс чтения: прочитано 120 из 350 страниц")
    db.upsert_fact(
        "reading.progress",
        {"total": 350, "remaining": 230, "unit": "страниц"},
        source["id"],
        "initial",
    )
    progress = {
        "type": "progress",
        "title": "Чтение",
        "current": 120,
        "total": 350,
        "unit": "страниц",
        "source_ids": ["F1"],
    }
    model = Model(
        {"action": "answer", "text": "Текущий прогресс.", "components": [progress]},
        {
            "action": "answer",
            "text": "Нет подтверждения.",
            "components": [progress | {"current": 999}],
        },
        {
            "action": "answer",
            "text": "Какой общий объём?",
            "components": [{"type": "progress", "title": "Чтение", "current": 120}],
        },
        {
            "action": "upsert_fact",
            "key": "reading.progress",
            "fact_id": 1,
            "value": {"total": 350, "remaining": 220, "unit": "страниц"},
            "title": "Чтение",
            "components": [progress | {"current": 130}],
        },
        permit(),
    )
    agent = Agent(db, Memory(), model)
    result = await agent.ask("Покажи прогресс чтения")
    assert result.components[0]["current"] == 120 and result.sources[0].fact_id == 1
    assert result.debug["llm_calls"] == 1
    assert result.debug["component_provenance"][0]["inputs"][0]["operation"] == "total - remaining"
    for _ in range(2):
        missing = await agent.ask("Покажи прогресс чтения")
        assert not missing.components and missing.debug["llm_calls"] == 1
        assert not missing.executed_actions
    updated = await agent.ask("Исправление: осталось 220 страниц", chat_id=42, message_id=2)
    assert updated.kind == "fact" and updated.components[0]["current"] == 130
    assert updated.executed_actions[0]["success"] and updated.debug["llm_calls"] == 2
    db.close()
