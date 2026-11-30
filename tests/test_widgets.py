import json
import zlib
from pathlib import Path

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendWidget
from test_v02_ux import Query, app, message

from personal_ai.renderer import render
from personal_ai.results import Result, Source
from personal_ai.widgets import REGISTRY, fallback, ground_components, validate_components, widget

FIXTURES = Path(__file__).resolve().parents[1] / "docs/generative-ui/examples"
COMPONENTS = json.loads((FIXTURES / "components.json").read_text())


@pytest.mark.parametrize("component", COMPONENTS, ids=lambda c: c["type"])
def test_catalog_html_and_complete_text_fallback(component):
    assert len(REGISTRY) == 12
    html = widget([component])
    assert component["title"] in html and "<script" not in html
    assert len(html.encode()) <= 32768 and len(zlib.compress(html.encode(), 9)) <= 4096
    text = fallback(component)
    assert component["title"] in text
    payload = Result("Ответ", components=[component]).snapshot()
    assert "Ответ" in render(payload)[0]
    # Fixtures remain examples; no personal storage or APIs are needed.


def test_composition_independent_validation_escaping_and_numeric_witnesses():
    composite = json.loads((FIXTURES / "composite.json").read_text())
    assert all(c["title"] in widget(composite["components"]) for c in composite["components"])
    progress = {"type": "progress", "title": '<script>&"', "remaining": 4, "total": 12}
    valid, evidence = ground_components([progress], "Общий объём 12, осталось 4", [])
    assert valid[0]["current"] == 8 and evidence[0]["inputs"][0]["remaining"] == 4
    html = widget(valid)
    assert "&lt;script&gt;&amp;&quot;" in html and "<script>" not in html
    assert "8 из 12" in fallback(valid[0]) and "66,7%" in fallback(valid[0])
    over = progress | {"current": 15, "remaining": None}
    assert "Цель превышена" in widget([over]) and "100.00%" in widget([over])
    assert "125,0%" in fallback(over) and "Осталось 0" in fallback(over)
    invalid = [
        progress | {"current": True},
        progress | {"total": 0},
        progress | {"current": float("nan")},
        progress | {"type": "app"},
        progress | {"callback_data": "cancel:1"},
        progress | {"title": "\x00"},
        {"type": "calendar", "title": "Февраль", "month": "2026-02", "days": [30]},
        {
            "type": "comparison",
            "title": "Выбор",
            "columns": ["A", "B"],
            "rows": [{"label": "x", "values": ["только одно"]}],
        },
    ]
    for bad in invalid:
        assert validate_components([bad, COMPONENTS[0]]) == validate_components([COMPONENTS[0]])
    assert len(validate_components([COMPONENTS[0]] * 4)) == 3
    assert not ground_components([COMPONENTS[0]], "Нет чисел", [])[0]
    assert not ground_components([progress | {"source_ids": ["F999"]}], "12 и 4", [])[0]
    sources = [
        Source("F1", "Актуальный факт", "Объём", "total = 12"),
        Source("F2", "Актуальный факт", "Остаток", "remaining = 4"),
    ]
    valid, evidence = ground_components(
        [progress | {"source_ids": ["F1", "F2"]}], "Покажи прогресс", sources
    )
    assert valid[0]["current"] == 8
    assert evidence[0]["inputs"][0]["remaining_source_id"] == "F2"
    sources = [
        Source(
            "F1",
            "Актуальный факт",
            "Прогресс",
            'progress = {"total":12,"current":8,"unit":"страниц"}',
        )
    ]
    assert ground_components(
        [
            {
                "type": "progress",
                "title": "Чтение",
                "total": 12,
                "current": 8,
                "unit": "страниц",
                "source_ids": ["F1"],
            }
        ],
        "Покажи прогресс",
        sources,
    )[0]
    bad_link = {
        "type": "knowledge",
        "title": "Итог",
        "summary": "Итог [F999]. https://unverified.example/phish",
    }
    safe = ground_components([bad_link], "Текст", [])[0][0]
    assert "F999" not in fallback(safe) and "unverified.example" not in fallback(safe)
    assert fallback({"type": "metric", "title": "Малая величина", "value": 1e-10}).endswith("1e-10")


async def test_native_widget_rejection_timeout_long_fallback_and_owner_callback(tmp_path):
    router = app(tmp_path)
    router.settings.telegram_ui_mode = "native"
    calls = []
    response = "sent"

    async def native(**kwargs):
        calls.append(kwargs)
        if response == "rejected":
            raise TelegramBadRequest(
                method=SendWidget(chat_id=42, html="x"), message="Bad Request: widget rejected"
            )
        if response == "unknown":
            raise TimeoutError
        if response == "unavailable":
            raise TelegramBadRequest(
                method=SendWidget(chat_id=42, html="x"),
                message="Bad Request: INPUT_MEDIA_WIDGET_NOT_ALLOWED",
            )
        return message(200, bot=True)

    router.bot.send_widget = native
    c = {"type": "progress", "title": "Чтение", "current": 120, "total": 350, "unit": "страниц"}
    result = Result("Из текущего сообщения.", components=[c])
    await router.reply(message(), result)
    assert len(calls) == 1 and not router.bot.sent
    assert calls[0]["protect_content"] and not calls[0]["allow_queries"]
    assert not calls[0]["is_shared"] and "120 из 350" in calls[0]["caption"]
    assert "debug" not in calls[0]["html"] and "source_ids" not in calls[0]["html"]
    q = Query(f"dbg:{result.trace_id}:0", number=200, user=9)
    await router.callback(q)
    assert q.answers == ["Недоступно"] and not router.bot.sent
    q = Query(f"dbg:{result.trace_id}:0", number=200)
    await router.callback(q)
    assert q.answers == [None] and len(router.bot.sent) == 1
    assert "Диагностика" in router.bot.sent[-1]["text"] and not router.bot.edited
    # Both original and new text traces remain bound to their own message IDs.
    assert router.storage.get_trace(result.trace_id, 42, 42, 200)["transport"] == "widget"
    response = "rejected"
    await router.reply(message(), Result("Fallback", components=[c]))
    assert "120 из 350" in router.bot.sent[-1]["text"]
    response = "unknown"
    before = len(router.bot.sent)
    await router.reply(message(), Result("Не дублировать", components=[c]))
    assert (
        len(router.bot.sent) == before + 1 and "подтвердить доставку" in router.bot.sent[-1]["text"]
    )
    assert "120 из 350" not in router.bot.sent[-1]["text"]
    before = len(calls)
    long = Result("Длинный ответ " * 700, components=[c])
    await router.reply(message(), long)
    assert len(calls) == before
    for p in range(30):
        page, _ = render(long.snapshot(), page=p)
        assert len(page.encode("utf-16-le")) // 2 < 4096
    assert "120 из 350" in render(long.snapshot(), page=999)[0]
    response = "unavailable"
    before = len(calls)
    await router.reply(message(), Result("Нет доступа к API", components=[c]))
    await router.reply(message(), Result("Тот же fallback", components=[c]))
    assert len(calls) == before + 1 and not router.widgets_available
    assert "120 из 350" in router.bot.sent[-1]["text"]
    router.storage.close()


async def test_image_delivery_text_sources_pagination_and_local_failure(tmp_path, monkeypatch):
    from personal_ai.widget_images import CardImageUnavailable

    router = app(tmp_path)
    photos = []

    async def raster(components):
        assert components[0]["type"] == "progress"
        return [b"synthetic PNG bytes"]

    async def send_photo(**kwargs):
        photos.append(kwargs)
        return message(200 + len(photos), bot=True)

    monkeypatch.setattr("personal_ai.telegram.render_card_images", raster)
    router.bot.send_photo = send_photo
    source = Source("D1", "Тестовый текст", "Чтение", "Прочитано 120 из 350 страниц.")
    c = {"type": "progress", "title": "Чтение", "current": 120, "total": 350, "unit": "страниц"}
    result = Result("Вот прогресс.", sources=[source], components=[c])
    await router.reply(message(), result)
    assert len(photos) == 1 and not router.bot.sent
    assert photos[0]["caption"] == "Вот прогресс."
    assert photos[0]["reply_markup"].inline_keyboard[0][0].text == "Текст"
    payload = router.storage.get_trace(result.trace_id, 42, 42, 201)
    assert payload["transport"] == "photo" and payload["debug"]["widget_status"] == "image"
    for mode in ("src", "ans"):
        query = Query(f"{mode}:{result.trace_id}:0", number=201)
        await router.callback(query)
        assert query.answers == [None]
    assert "120 из 350" in router.bot.sent[-1]["text"]
    assert "Прочитано 120 из 350" in router.bot.sent[-2]["text"]
    assert not router.bot.edited  # Static PNG remains; each text reveal has its own bound trace.
    forbidden = Query(f"src:{result.trace_id}:0", number=201, user=9)
    await router.callback(forbidden)
    assert forbidden.answers == ["Недоступно"]
    long = Result("Большой ответ " * 500, components=[c])
    await router.reply(message(), long)
    assert len(photos[-1]["caption"]) < 1024 and "Полный текст" in photos[-1]["caption"]
    query = Query(f"ans:{long.trace_id}:0", number=202)
    await router.callback(query)
    assert "Большой ответ" in router.bot.sent[-1]["text"]

    async def unavailable(components):
        raise CardImageUnavailable("Browser unavailable")

    monkeypatch.setattr("personal_ai.telegram.render_card_images", unavailable)
    await router.reply(message(), Result("Fallback", components=[c]))
    assert "120 из 350" in router.bot.sent[-1]["text"]
    router.storage.close()
