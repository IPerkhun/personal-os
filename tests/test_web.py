import json

import httpx
import pytest

from personal_ai.agent import Agent
from personal_ai.storage import Storage
from personal_ai.web_search import (
    WebHit,
    WebSearch,
    WebSearchUnavailable,
    needs_fresh_web,
    private_question,
)


class Memory:
    degraded_reason = None

    def __init__(self, hits=()):
        self.hits, self.queries = list(hits), []

    async def search(self, query, limit=3):
        self.queries.append(query)
        return self.hits


class Model:
    def __init__(self, *actions):
        self.actions = iter(actions)
        self.prompts = []

    async def complete(self, messages):
        self.prompts.append(messages)
        return json.dumps(next(self.actions), ensure_ascii=False)


class Web:
    enabled = True

    def __init__(self):
        self.queries = []

    async def search(self, question):
        self.queries.append(question)
        return [WebHit("Официальная документация", "https://example.org/docs", "Версия 4.2")]


async def test_fresh_public_questions_use_web_and_real_source_ids(tmp_path):
    db = Storage(tmp_path / "memory.db")
    memory, web = Memory(), Web()
    model = Model(
        {"action": "web_search"},
        {
            "action": "answer",
            "text": "Текущая версия 4.2 [W1]. [W99] https://invented.example/fake",
        },
    )
    question = "Какая последняя версия библиотеки?"
    result = await Agent(db, memory, model, web).ask(question)
    assert web.queries == [question] and not memory.queries
    assert "[W1]" in result and "https://example.org/docs" in result
    assert "[W99]" not in result and "invented.example" not in result
    assert not db.history()
    assert db.conn.execute("SELECT count(*) FROM dialog").fetchone()[0] == 2
    unsupported = await Agent(
        db,
        memory,
        Model({"action": "answer", "text": "Точно версия 999"}),
        web,
    ).ask(question)
    assert "подтвердить ответ" in unsupported and "999" not in unsupported
    db.close()


async def test_uncertainty_web_never_sends_model_query_or_private_memory(tmp_path):
    from personal_ai.retrieval import SearchHit

    db = Storage(tmp_path / "memory.db")
    memory = Memory([SearchHit(1, "PRIVATE_FROM_NOTE", "2026-11-30", None)])
    web = Web()
    model = Model(
        {"action": "web_search", "query": "PRIVATE_FROM_NOTE"},
        {"action": "answer", "text": "Объяснение по документации [W1]"},
    )
    question = "Как устроен редкий алгоритм?"
    await Agent(db, memory, model, web).ask(question)
    assert web.queries == [question]
    assert "PRIVATE_FROM_NOTE" in json.dumps(model.prompts, ensure_ascii=False)
    private_model = Model(
        {"action": "web_search"},
        {"action": "answer", "text": "В памяти нет вашего адреса."},
    )
    await Agent(db, memory, private_model, web).ask("Какой мой адрес?")
    assert web.queries == [question]
    image_model = Model(
        {"action": "web_search"},
        {"action": "answer", "text": "Не вижу изображение, доступна только подпись."},
    )
    await Agent(db, memory, image_model, web).ask(
        "Что сейчас на этом фото?",
        unread_attachment=True,
    )
    assert web.queries == [question]
    assert "байты/изображение/звук недоступны" in image_model.prompts[0][0]["content"]
    document_model = Model(
        {"action": "web_search", "query": "PRIVATE_FROM_DOCUMENT"},
        {"action": "answer", "text": "Срок в пятницу [D1]. Выдумка [D99]."},
    )
    answer = await Agent(db, memory, document_model, web).ask(
        "Какой срок в документе сейчас?",
        document={
            "name": "plan.txt",
            "text": "PRIVATE_FROM_DOCUMENT: срок в пятницу",
            "truncated": False,
        },
    )
    assert web.queries == [question] and "[D1] Документ: plan.txt" in answer
    assert "[D99]" not in answer
    assert "PRIVATE_FROM_DOCUMENT" in document_model.prompts[0][-1]["content"]
    db.close()


async def test_web_failure_is_honest_and_results_exclude_unsafe_links(tmp_path):
    assert not needs_fresh_web("Напиши сценарий короткого ролика")
    assert private_question("What is my current account balance?")
    synthetic_key = "sk-proj-" + "x" * 30
    assert not needs_fresh_web(f"Какие сейчас права у {synthetic_key}?")

    def response(request):
        assert str(request.url).startswith("https://www.bing.com/search?")
        assert request.url.params["q"] == "тест"
        assert request.url.params["format"] == "rss"
        return httpx.Response(
            200,
            text="""<rss><channel>
            <item><title>bad</title><link>javascript:alert(1)</link></item>
            <item><title>local</title><link>http://127.0.0.1/private</link></item>
            <item><title>valid</title><link>https://example.org/docs</link>
            <description>snippet</description></item></channel></rss>""",
        )

    query_model = Model({"query": "тест"})
    search = WebSearch(transport=httpx.MockTransport(response), query_model=query_model)
    with pytest.raises(WebSearchUnavailable, match="секрет"):
        await search.search(f"проверь {synthetic_key}")
    hits = await search.search("тест")
    assert len(hits) == 1 and hits[0].url == "https://example.org/docs"
    assert "Вопрос для поиска: тест" in query_model.prompts[0][-1]["content"]
    assert len(query_model.prompts[0]) == 2

    def fail(request):
        raise httpx.ConnectError("provider failure: PRIVATE_QUERY")

    search = WebSearch(transport=httpx.MockTransport(fail))
    with pytest.raises(WebSearchUnavailable) as error:
        await search.search("PRIVATE_QUERY")
    assert "PRIVATE_QUERY" not in str(error.value)
    db = Storage(tmp_path / "memory.db")
    model = Model()
    blocked = await Agent(db, Memory(), model, WebSearch()).ask(
        "A" * 485 + " " + synthetic_key,
        force_web=True,
    )
    assert "секрет" in blocked
    result = await Agent(db, Memory(), model, search).ask("новости сегодня")
    assert "Проверить сведения не удалось" in result and not model.prompts
    disabled = WebSearch(enabled=False)
    with pytest.raises(WebSearchUnavailable, match="выключен"):
        await disabled.search("вопрос")
    db.close()
