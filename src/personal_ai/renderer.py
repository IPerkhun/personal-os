"""Native Telegram cards: data stays separate from safe, paginated HTML."""

import json
import math
import re
from datetime import datetime
from html import escape
from zoneinfo import ZoneInfo

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from personal_ai.web_search import safe_url

MONTHS = (
    "января",
    "февраля",
    "марта",
    "апреля",
    "мая",
    "июня",
    "июля",
    "августа",
    "сентября",
    "октября",
    "ноября",
    "декабря",
)


def keyboard(rows):
    return (
        InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text=label, callback_data=data) for label, data in row]
                for row in rows
                if row
            ]
        )
        if any(rows)
        else None
    )


def plain_answer(text):
    text = re.sub(r"\[(?:#\d+|[NFDW]\d+|H\d+V\d+)\]", "", text)
    return re.sub(r" +([.,!?;:])", r"\1", text).strip()


def escaped_pages(text, limit=2700):
    """Split plain text before adding HTML; prefer whole lines or words."""
    pages = []
    while text:
        units, end = 0, 0
        for char in text:
            size = len(escape(char).encode("utf-16-le")) // 2
            if units + size > limit:
                break
            units += size
            end += 1
        if end < len(text):
            boundary = max(text.rfind("\n", end // 2, end), text.rfind(" ", end // 2, end))
            if boundary > 0:
                end = boundary + 1
        pages.append(escape(text[:end]))
        text = text[end:]
    return pages or [""]


def rich_text(escaped):
    # Only this small, controlled subset is supported; model HTML is always escaped.
    return re.sub(r"\*\*([^*\n]+)\*\*", r"<b>\1</b>", escaped)


def html_size(text):
    return len(text.encode("utf-16-le")) // 2


def rich_pages(text, reserved=0):
    # The shortest bold span grows from **x** (5) to <b>x</b> (8).
    limit = min(2300, max(400, (3800 - reserved) * 5 // 8))
    return [rich_text(part) for part in escaped_pages(text, limit)]


def date_text(value, timezone="Europe/Moscow", with_time=False):
    try:
        date = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if date.tzinfo:
            date = date.astimezone(ZoneInfo(timezone))
        text = f"{date.day} {MONTHS[date.month - 1]} {date.year}"
        return text + (f" · {date:%H:%M}" if with_time else "")
    except (ValueError, TypeError, AttributeError, KeyError):
        return "Дата не указана"


def data_date(payload):
    sources = payload.get("sources", [])
    if not sources or any(s["kind"] == "Интернет" for s in sources):
        return ""
    dates = {
        date_text(s.get("date", ""), payload.get("timezone", "Europe/Moscow")) for s in sources
    }
    if len(dates) == 1 and "Дата не указана" not in dates:
        return "По данным от " + dates.pop() + "."
    return ""


def number(value):
    return format(value, ",.12g").replace(",", "\u202f").replace(".", ",")


def progress_card(progress):
    total, used, remaining = (progress.get(k) for k in ("total", "used", "remaining"))
    if any(type(v) not in {int, float} or not math.isfinite(v) for v in (total, used, remaining)):
        return None
    if total <= 0 or used < 0 or remaining < 0 or not math.isclose(used + remaining, total):
        return None
    ratio = used / total
    filled = min(12, int(ratio * 12 + 1e-9))
    bar = "🟩" * filled + "⬜" * (12 - filled)
    label = escape(str(progress.get("label") or "Прогресс")[:120])
    unit = str(progress.get("unit") or "").strip()[:40]
    suffix = " " + escape(unit) if unit else ""
    percent = f"{ratio * 100:.1f}".rstrip("0").rstrip(".").replace(".", ",")
    return (
        f"<b>{label}</b>\n\n"
        f"Использовано <b>{number(used)} из {number(total)}</b>{suffix}\n"
        f"Осталось <b>{number(remaining)}</b>\n\n"
        f"{bar}\n<b>{percent}%</b> выполнено"
    )


def reminder_card(row, timezone):
    timezone = row.get("timezone") or timezone
    try:
        due = datetime.fromisoformat(row["due_at"]).astimezone(ZoneInfo(timezone))
    except (ValueError, TypeError, KeyError):
        return None
    zone = "МСК" if timezone == "Europe/Moscow" else timezone
    body = escape(row["text"])
    if len(body.encode("utf-16-le")) // 2 > 2200:
        return None
    clock = f"{due:%H:%M} {escape(zone)}"
    if row.get("period") == "weekly":
        days = ("понедельник", "вторник", "среду", "четверг", "пятницу", "субботу", "воскресенье")
        prefix = "Каждую" if due.weekday() in {2, 4, 5} else "Каждый"
        if due.weekday() == 6:
            prefix = "Каждое"
        schedule = f"{prefix} {days[due.weekday()]} · {clock}"
    elif row.get("recurring"):
        schedule = "Каждый день · " + clock
    else:
        schedule = date_text(row["due_at"], timezone) + " · " + clock
    return (
        "<b>🔔 Напоминание создано</b>\n\n"
        f"<b>{schedule}</b>\n{body}\n\n"
        f"<i>Ближайшее: {date_text(row['due_at'], timezone)}, {due:%H:%M}</i>"
    )


def source_pages(source, timezone):
    title = escape(source["title"][:140])
    kind = escape(source["kind"])
    date = date_text(source.get("date", ""), timezone, with_time=True)
    date_label = "Найдено" if source["kind"] == "Интернет" else "Данные"
    text = source["text"]
    detail, value_pages = "", []
    if source["kind"] == "Актуальный факт" and "\nИсходное сообщение: " in text:
        current, text = text.split("\nИсходное сообщение: ", 1)
        _, separator, value = current.partition(" = ")
        if separator:
            try:
                structured = json.loads(value)
                if isinstance(structured, dict) and {"total", "remaining"} <= structured.keys():
                    value = (
                        f"Всего {number(structured['total'])} · "
                        f"осталось {number(structured['remaining'])}"
                    )
            except (ValueError, TypeError, KeyError):
                pass
            parts = escaped_pages(value, 350)
            detail = f"\nТекущее значение: <b>{parts[0]}{'…' if len(parts) > 1 else ''}</b>\n"
            if len(parts) > 1:
                value_pages = [
                    f"<b>{title}</b>\n<i>{kind} · данные: {date}</i>\n\n"
                    f"<b>Полное актуальное значение</b>\n<blockquote>{part}</blockquote>"
                    for part in escaped_pages(value, 1900)
                ]
    evidence = source.get("evidence", "Найденный контекст; подтверждение не установлено.")
    return [
        f"<b>{title}</b>\n<i>{kind} · {date_label.lower()}: {date}</i>\n{detail}\n"
        f"<blockquote>{part}</blockquote>\n<i>{escape(evidence)}</i>"
        for part in escaped_pages(text, 1900)
    ] + value_pages


def render(payload, mode="ans", page=0):
    trace = payload["trace_id"]
    sources = payload.get("sources", [])
    actions = payload.get("executed_actions", [])
    timezone = payload.get("timezone", "Europe/Moscow")
    rows, source_links = [], []
    if mode == "src":
        pages = []
        for source in sources:
            parts = source_pages(source, timezone)
            pages += parts
            link = safe_url(source.get("url")) if source.get("url") else None
            source_links.extend([link] * len(parts))
        pages = pages or ["Источников нет."]
        rows.append([("Назад", f"ans:{trace}:0"), ("Технические подробности", f"dbg:{trace}:0")])
    elif mode == "dbg":
        debug = payload.get("debug", {})
        lines = ["Диагностика"]
        for key, label in [
            ("model", "Модель"),
            ("latency_ms", "Время, мс"),
            ("mode", "Режим поиска"),
            ("candidate_count", "Кандидаты"),
            ("result_count", "Результаты"),
        ]:
            value = debug.get(key)
            lines.append(f"{label}: {value if value is not None else '—'}")
        used = debug.get("prompt_source_ids", [])
        lines.append("Переданы модели: " + (", ".join(used) or "—"))
        for source in debug.get("prompt_sources", sources):
            lines.append("\n" + source["id"])
            for key, label in [
                ("note_id", "Note ID"),
                ("chunk_id", "Chunk ID"),
                ("fact_id", "Fact ID"),
                ("fact_key", "Ключ факта"),
                ("bm25_rank", "BM25 rank"),
                ("vector_rank", "Vector rank"),
                ("cosine_distance", "Cosine distance"),
                ("rrf", "RRF"),
            ]:
                value = source.get(key)
                lines.append(f"{label}: {value if value is not None else '—'}")
        for candidate in debug.get("candidates", []):
            lines.append(
                "\nКандидат: "
                + ", ".join(f"{k}={v if v is not None else '—'}" for k, v in candidate.items())
            )
        pages = escaped_pages("\n".join(lines))
        rows.append([("Назад", f"ans:{trace}:0")])
        if sources:
            rows.append([("К источникам", f"src:{trace}:0")])
    elif mode == "note":
        pages = [
            "<b>Сохранённая запись</b>\n\n" + p
            for p in escaped_pages(payload.get("note_text", "Запись недоступна."))
        ]
        rows.append([("Назад", f"ans:{trace}:0")])
    else:
        kind = payload.get("kind", "answer")
        text = plain_answer(payload["text"]) or "Недостаточно данных для ответа."
        footer = data_date(payload)
        tail = "\n\n<i>" + footer + "</i>" if footer else ""
        if payload.get("subtitle"):
            tail += "\n\n<i>" + escape(payload["subtitle"][:200]) + "</i>"
        if kind == "progress":
            card = progress_card(payload.get("progress") or {})
            status = "<i>✓ Сведения обновлены</i>\n\n" if actions else ""
            pages = (
                [status + card]
                if card
                else ["Для прогресса нужны общий объём и актуальный остаток."]
            )
        elif kind == "saved":
            title = payload.get("title") or "\n".join(text.splitlines()[1:]) or "Запись"
            pages = [
                "<b>✓ Сохранено</b>\n\n<b>" + p + "</b>"
                for p in escaped_pages(title, min(2700, 3750 - html_size(tail)))
            ]
        elif kind == "reminder":
            record = next((a.get("reminder") for a in actions if a.get("reminder")), None)
            card = reminder_card(record, timezone) if record else None
            if card and html_size(card + tail) > 3800:
                card = None
            detail = "\n".join(text.splitlines()[1:]) or text
            pages = (
                [card]
                if card
                else [
                    "<b>🔔 Напоминание создано</b>\n\n" + p
                    for p in escaped_pages(detail, min(2700, 3750 - html_size(tail)))
                ]
            )
        elif kind == "fact":
            head = (
                "<b>" + escape(payload["title"][:120]) + "</b>\n\n" if payload.get("title") else ""
            )
            pages = rich_pages(text, html_size(head + tail))
            pages[0] = head + pages[0]
        else:
            pages = rich_pages(text, html_size(tail))
        pages[-1] += tail
        if sources:
            rows.append([(f"Источники · {len(sources)}", f"src:{trace}:0")])
        if any(a.get("action") == "save_note" and a.get("success") for a in actions):
            rows.append([("Открыть запись", f"note:{trace}:0")])
        if any(a.get("action") == "create_reminder" and a.get("success") for a in actions):
            rows.append([("Отменить", f"cancel:{trace}:0")])
    page = max(0, min(page, len(pages) - 1))
    if len(pages) > 1:
        nav = []
        if page:
            nav.append(("‹", f"{mode}:{trace}:{page - 1}"))
        nav.append((f"{page + 1}/{len(pages)}", f"{mode}:{trace}:{page}"))
        if page + 1 < len(pages):
            nav.append(("›", f"{mode}:{trace}:{page + 1}"))
        rows.insert(0, nav)
    markup = keyboard(rows)
    if mode == "src" and source_links and source_links[page]:
        markup.inline_keyboard.append(
            [InlineKeyboardButton(text="Открыть источник", url=source_links[page])]
        )
    return pages[page], markup
