import asyncio
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from types import SimpleNamespace

from aiogram.types import Message, User

from personal_ai.config import Settings
from personal_ai.renderer import escaped_pages, render
from personal_ai.results import Result, Source
from personal_ai.scheduler import Scheduler
from personal_ai.storage import Storage
from personal_ai.telegram import OwnerGate, TelegramApp


def message(number=1, bot=False, thread=None):
    return Message.model_validate(
        {
            "message_id": number,
            "date": 1780000000,
            "chat": {"id": 42, "type": "private"},
            "message_thread_id": thread,
            "from": {"id": 100 if bot else 42, "is_bot": bot, "first_name": "User"},
            "text": "вопрос",
        }
    )


class Bot:
    def __init__(self):
        self.sent, self.edited, self.typing = [], [], []

    async def send_message(self, **kwargs):
        self.sent.append(kwargs)
        return message(len(self.sent) + 100, bot=True)

    async def edit_message_text(self, **kwargs):
        self.edited.append(kwargs)

    async def send_chat_action(self, **kwargs):
        self.typing.append(kwargs)


class Query:
    def __init__(self, data, number=101, user=42, thread=None):
        self.data, self.message = data, message(number, True, thread)
        self.from_user = User(id=user, is_bot=False, first_name="User")
        self.answers = []

    async def answer(self, text=None):
        self.answers.append(text)


def app(tmp_path):
    db = Storage(tmp_path / "ux.db")
    gate = OwnerGate(db, 42)
    db.set_meta("owner_chat_id", "42")
    return TelegramApp(Settings(), db, None, SimpleNamespace(), Scheduler(db, None), Bot(), gate)


async def test_trace_callbacks_snapshot_back_and_owner_binding(tmp_path):
    router = app(tmp_path)
    source = Source(
        "N8",
        "Личная заметка",
        "Запись",
        "Точный средний chunk <&> без начала заметки",
        "2026-11-30",
        note_id=2,
        chunk_id=8,
    )
    result = Result(
        "Осталось 4 [N8].",
        sources=[source],
        debug={
            "model": "test",
            "latency_ms": 3,
            "prompt_source_ids": ["N8"],
            "prompt_sources": [source.__dict__],
        },
    )
    await router.reply(message(), result)
    assert "[N8]" not in router.bot.sent[0]["text"] and "chunk" not in router.bot.sent[0]["text"]
    trace = result.trace_id
    source.text = "retrieval changed afterwards"
    for data in [f"src:{trace}:0", f"dbg:{trace}:0", f"ans:{trace}:0", f"ans:{trace}:0"]:
        q = Query(data)
        await router.callback(q)
        assert len(q.answers) == 1
    assert "Точный средний chunk &lt;&amp;&gt;" in router.bot.edited[0]["text"]
    assert "Cosine distance: —" in router.bot.edited[1]["text"]
    assert router.bot.edited[2]["text"] == router.bot.sent[0]["text"]
    count = len(router.bot.edited)
    for query in [
        Query(f"src:{trace}:0", user=9),
        Query(f"src:{trace}:0", number=999),
        Query(f"src:{trace}:0", thread=7),
        Query("src:unknown:0"),
    ]:
        await router.callback(query)
        assert len(query.answers) == 1
    assert len(router.bot.edited) == count
    for i in range(101):
        router.storage.save_trace(f"other-{i}", {}, 42, 42)
    expired = Query(f"src:{trace}:0")
    await router.callback(expired)
    assert "недоступен" in expired.answers[0] and len(router.bot.edited) == count
    router.storage.close()


async def test_html_pagination_typing_and_real_reminder_cancel(tmp_path):
    class Tags(HTMLParser):
        def __init__(self):
            super().__init__()
            self.stack = []

        def handle_starttag(self, tag, attrs):
            self.stack.append(tag)

        def handle_endtag(self, tag):
            assert self.stack.pop() == tag

    for raw in ["<&>🙂 **важное** " * 1500, "**x** " * 2000]:
        payload = Result(raw, subtitle="&" * 200).snapshot()
        # A generous page bound also checks the final-page clamp.
        for page in range(len(escaped_pages(raw, 500))):
            html, markup = render(payload, page=page)
            parser = Tags()
            parser.feed(html)
            assert not parser.stack and len(html.encode("utf-16-le")) // 2 < 4096
            assert "<script>" not in html
            assert all(
                len(b.callback_data.encode()) <= 64 for row in markup.inline_keyboard for b in row
            )
    router = app(tmp_path)
    try:
        async with router.typing(message()):
            await asyncio.sleep(0.01)
            raise ValueError("simulated failure")
    except ValueError:
        pass
    assert router.bot.typing
    due = datetime.now(UTC) + timedelta(hours=1)
    reminder = router.scheduler.create(42, "проверка", due)
    result = Result(
        "Напоминание создано",
        "reminder",
        [{"success": True, "action": "create_reminder", "id": reminder}],
    )
    await router.reply(message(), result)
    for _ in range(2):
        q = Query(f"cancel:{result.trace_id}:0")
        await router.callback(q)
        assert len(q.answers) == 1
    assert router.scheduler.get(reminder, 42)["status"] == "cancelled"
    assert "отменено" in router.bot.edited[-1]["text"]
    assert router.bot.edited[-1]["reply_markup"] is None
    router.storage.close()


def test_reference_cards_progress_dates_and_human_sources():
    source = Source(
        "F1",
        "Актуальный факт",
        "Прогресс абонемента",
        'fitness.membership = {"total":12,"remaining":4}\n'
        "Исходное сообщение: Абонемент на 12 занятий, осталось 4 <&>.",
        "2026-11-30T12:00:00+00:00",
        fact_id=1,
        fact_key="fitness.membership",
    )
    result = Result(
        "Прогресс",
        sources=[source],
        components=[
            {
                "type": "progress",
                "title": "Прогресс абонемента",
                "total": 12,
                "current": 8,
                "unit": "занятий",
                "source_ids": ["F1"],
            }
        ],
    )
    payload = result.snapshot()
    html, markup = render(payload)
    assert "8 из 12 занятий" in html and "Осталось 4 занятий" in html
    assert html.count("🟩") == 8 and html.count("⬜") == 4 and "66,7%" in html
    assert "30 ноября 2026" in html and "2026-11-30" not in html
    assert markup.inline_keyboard[0][0].text == "Источники · 1"
    html, _ = render(payload, "src")
    assert "Всего 12 · осталось 4" in html and "&lt;&amp;&gt;" in html
    assert "fitness.membership" not in html
    html, _ = render(payload, "dbg")
    assert "Ключ факта: fitness.membership" in html
    invalid = payload | {"components": [result.components[0] | {"current": -1}]}
    assert "8 из 12" not in render(invalid)[0] and "Прогресс" in render(invalid)[0]
    saved = Result("✓ Сохранено", "saved", title="Статья для проекта <&>").snapshot()
    html, markup = render(saved)
    assert "<b>✓ Сохранено</b>" in html and "Статья для проекта &lt;&amp;&gt;" in html
    assert markup is None
    plain = Result("Осталось **4 занятия**.", debug={"model": "test"}).snapshot()
    assert render(plain)[0] == "Осталось <b>4 занятия</b>." and render(plain)[1] is None
