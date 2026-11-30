import json

import httpx
import pytest

from personal_ai.agent import Agent
from personal_ai.storage import Storage
from personal_ai.web_search import (
    WebHit,
    WebSearch,
    WebSearchUnavailable,
    contains_secret,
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


def permit(query="", allowed=True):
    return {"allowed": allowed, "query": query, "sensitive": not allowed, "time_explicit": False}


async def test_explicit_semantic_web_uses_clean_query_and_real_source_ids(tmp_path):
    db = Storage(tmp_path / "memory.db")
    memory, web = Memory(), Web()
    model = Model(
        {"action": "web_search"},
        permit("library latest version"),
        {
            "action": "answer",
            "text": "Текущая версия 4.2 [W1]. [W99] https://invented.example/fake",
        },
    )
    question = "Поищи в интернете последнюю версию библиотеки"
    result = await Agent(db, memory, model, web).ask(question)
    assert web.queries == ["library latest version"]
    assert result.sources[0].id == "W1" and result.sources[0].url == "https://example.org/docs"
    assert "[W99]" not in result.text and "invented.example" not in result.text
    assert not db.history()
    assert db.conn.execute("SELECT count(*) FROM dialog").fetchone()[0] == 2
    unsupported = await Agent(
        db,
        memory,
        Model(permit("library latest version"), {"action": "answer", "text": "Точно версия 999"}),
        web,
    ).ask(question, force_web=True)
    assert "подтвердить ответ" in unsupported.text and "999" not in unsupported.text
    db.close()


async def test_web_authorization_never_sees_history_memory_or_documents(tmp_path):
    from personal_ai.retrieval import SearchHit

    db = Storage(tmp_path / "memory.db")
    memory = Memory([SearchHit(1, "PRIVATE_FROM_NOTE", "2026-11-30", None)])
    web = Web()
    model = Model(
        {"action": "web_search", "query": "PRIVATE_FROM_NOTE"},
        permit("rare algorithm documentation"),
        {"action": "answer", "text": "Объяснение по документации [W1]"},
    )
    question = "Найди во внешних источниках описание редкого алгоритма"
    await Agent(db, memory, model, web).ask(question)
    assert web.queries == ["rare algorithm documentation"]
    authorization = json.dumps(model.prompts[1], ensure_ascii=False)
    assert "PRIVATE_FROM_NOTE" not in authorization and question in authorization
    private_model = Model({"action": "web_search"}, permit(allowed=False))
    await Agent(db, memory, private_model, web).ask("Какой мой адрес?")
    image_model = Model({"action": "web_search"})
    await Agent(db, memory, image_model, web).ask("Что на фото?", unread_attachment=True)
    assert len(web.queries) == 1
    assert "байты/изображение/звук недоступны" in image_model.prompts[0][0]["content"]
    document_model = Model({"action": "answer", "text": "Срок в пятницу [D1]. Выдумка [D99]."})
    answer = await Agent(db, memory, document_model, web).ask(
        "Какой срок в документе?",
        document={
            "name": "plan.txt",
            "text": "PRIVATE_FROM_DOCUMENT: срок в пятницу",
            "truncated": False,
        },
    )
    assert len(web.queries) == 1 and answer.sources[0].title == "plan.txt"
    assert "[D99]" not in answer.text
    assert "PRIVATE_FROM_DOCUMENT" in document_model.prompts[0][-1]["content"]
    db.close()


async def test_web_failure_is_honest_and_results_exclude_unsafe_links(tmp_path):
    synthetic_key = "sk-proj-" + "x" * 30
    assert contains_secret(synthetic_key)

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
    assert "секрет" in blocked.text
    result = await Agent(db, Memory(), Model(permit("public news")), search).ask(
        "новости", force_web=True
    )
    assert "Проверить сведения не удалось" in result.text and not model.prompts
    disabled = WebSearch(enabled=False)
    with pytest.raises(WebSearchUnavailable, match="выключен"):
        await disabled.search("вопрос")
    db.close()
