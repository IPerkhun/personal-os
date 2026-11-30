"""Safe, paginated native Telegram HTML. No model or retrieval calls here."""

import re
from html import escape

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from personal_ai.web_search import safe_url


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
    return re.sub(r"\[(?:#\d+|[NFDW]\d+|H\d+V\d+)\]", "", text).strip()


def escaped_pages(text, limit=3000):
    """Split before adding tags; escaped entities and UTF-16 pairs stay intact."""
    pages, current, units = [], [], 0
    for char in text:
        part = escape(char)
        size = len(part.encode("utf-16-le")) // 2
        if units + size > limit:
            pages.append("".join(current))
            current, units = [], 0
        current.append(part)
        units += size
    if current or not pages:
        pages.append("".join(current))
    return pages


def render(payload, mode="ans", page=0):
    trace = payload["trace_id"]
    sources = payload.get("sources", [])
    actions = payload.get("executed_actions", [])
    rows = []
    source_links = []
    if mode == "src":
        pages = []
        for source in sources:
            title = escape(source["title"][:180])
            date = escape(source.get("date", "") or "Дата не указана")
            kind = escape(source["kind"])
            evidence = escape(
                source.get("evidence", "Найденный контекст; подтверждение не установлено.")
            )
            link = safe_url(source.get("url")) if source.get("url") else None
            for excerpt in escaped_pages(source["text"], 2200):
                pages.append(
                    f"<b>{title}</b>\n{kind} · {date}\n\n"
                    f"<blockquote>{excerpt}</blockquote>\n{evidence}"
                )
                source_links.append(link)
        pages = pages or ["Источников нет."]
        rows.append([("Назад", f"ans:{trace}:0"), ("Debug", f"dbg:{trace}:0")])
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
        text = plain_answer(payload["text"])
        pages = escaped_pages(text)
        pages = [re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", p) for p in pages]
        if payload.get("kind") in {"saved", "reminder"}:
            pages[0] = re.sub(r"^([^\n]+)", r"<b>\1</b>", pages[0], count=1)
        if sources:
            rows.append([(f"Источники · {len(sources)}", f"src:{trace}:0")])
        elif payload.get("debug"):
            rows.append([("Debug", f"dbg:{trace}:0")])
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
