"""Illustrative aiogram renderer, not a drop-in module. Integrate with owner gate,
trace repository, length-safe HTML rendering, callback dispatcher and scheduler.
No network actions at import. Values must originate from real tool results.
"""
from html import escape
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup


def keyboard(*rows):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=label, callback_data=key) for label, key in row]
        for row in rows
    ])


def answer_view(text: str, trace_id: str, source_count: int):
    # For rich formatting, render validated segments, never raw LLM HTML.
    return escape(text), (keyboard([(f"Источники · {source_count}", f"src:{trace_id}")])
                          if source_count else None)


def source_view(trace_id: str, sources: list[dict]):
    parts = ["<b>Источники</b>"]
    for item in sources:
        parts.append(f"<b>{escape(str(item['title']))}</b>\n"
                     f"{escape(str(item['date']))}\n"
                     f"<blockquote>{escape(str(item['context_excerpt']))}</blockquote>")
    return "\n\n".join(parts), keyboard([("Назад", f"ans:{trace_id}"),
                                            ("Debug", f"dbg:{trace_id}")])


def debug_view(trace_id: str, trace: dict):
    labels = {"model": "Модель", "latency_ms": "Время, мс", "mode": "Поиск",
              "note_id": "Note ID", "chunk_id": "Chunk ID", "bm25_rank": "BM25 rank",
              "vector_rank": "Vector rank", "cosine_distance": "Cosine distance", "rrf": "RRF"}
    rows = [f"{label}: <code>{escape(str(trace.get(key) if trace.get(key) is not None else '—'))}</code>"
            for key, label in labels.items()]
    return "<b>Диагностика поиска</b>\n\n" + "\n".join(rows), keyboard([("К источникам", f"src:{trace_id}")])


def saved_view(title: str, record_id: str):
    return f"<b>✓ Сохранено</b>\n\n{escape(title)}", keyboard([("Открыть запись", f"note:{record_id}")])


def reminder_view(description: str, exact_schedule: str, reminder_id: str):
    return (f"<b>🔔 Напоминание создано</b>\n\n{escape(exact_schedule)}\n{escape(description)}",
            keyboard([("Отменить", f"cancel:{reminder_id}")]))

# Integration pattern: await bot.send_chat_action(chat_id, 'typing', ...)
# Then send_message(..., parse_mode='HTML', reply_markup=markup).
# Callback: authorize owner/chat/message, load immutable trace, validate ID,
# callback.answer(), then edit_text(..., parse_mode='HTML', reply_markup=markup).
# Do not trust callback_data by itself. IDs must be short enough for 64 bytes.
