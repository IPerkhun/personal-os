import asyncio
import secrets
import time
from contextlib import asynccontextmanager, suppress
from io import BytesIO
from pathlib import PurePosixPath

from aiogram import Bot, Dispatcher
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramEntityTooLarge,
    TelegramNetworkError,
)
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from personal_ai.documents import (
    MAX_FILE_BYTES,
    SUPPORTED_SUFFIXES,
    DocumentError,
    extract_document,
)
from personal_ai.models import ModelUnavailable
from personal_ai.renderer import html_size, render
from personal_ai.results import Result, note_source
from personal_ai.scheduler import parse_reminder
from personal_ai.widget_images import CardImageUnavailable, render_card_images
from personal_ai.widget_transport import send_widget
from personal_ai.widgets import fits_height, validate_components, widget

HELP = """Помощник готов.
Пишите обычным текстом для диалога. Он не сохраняется как заметка.
/save текст — сохранить (или «запомни …», «сохрани заметку: …»)
Пересланный текст сохраняется. Пометка к пересылке: /save текст через Reply.
/search запрос — найти (или «найди запрос»)
/ask вопрос — спросить (или «вопрос: …»); обычный текст делает то же самое
/web запрос — поиск в интернете (или «поищи в интернете …», «найди в интернете …»)
/remind завтра в 10:00 текст — напомнить
/remind через 5 минут текст — напомнить
/reminders — список; /cancel ID — отменить
/checkin 09:00 — ежедневный вопрос; /checkin off — выключить
/status — состояние; /reindex — перестроить индекс
Файлы: PDF с текстом, DOCX, TXT/MD/CSV. Пришлите файл для обсуждения;
«сохрани файл» или /save в Reply — добавить его текст в память.
Фото и голос пока не распознаются. Ссылки в заметках сохраняются как текст."""

# Служебные сообщения (таймер удаления, темы, закрепление и т. п.) не являются вложениями.
USER_CONTENT_TYPES = {
    "text",
    "photo",
    "document",
    "audio",
    "voice",
    "video",
    "video_note",
    "animation",
    "sticker",
    "live_photo",
    "contact",
    "location",
    "venue",
    "poll",
    "dice",
    "game",
    "story",
    "paid_media",
    "checklist",
}
CONTENT_NAMES = {
    "photo": "фото",
    "document": "файл",
    "audio": "аудиофайл",
    "voice": "голосовое сообщение",
    "video": "видео",
    "video_note": "видеосообщение",
    "animation": "анимацию",
    "sticker": "стикер",
    "live_photo": "живое фото",
    "contact": "контакт",
    "location": "геопозицию",
    "venue": "место",
    "poll": "опрос",
    "dice": "игровой результат",
    "game": "игру",
    "story": "историю",
    "paid_media": "платное медиа",
    "checklist": "список задач",
}


class LimitedBuffer(BytesIO):
    def write(self, data):
        if self.tell() + len(data) > MAX_FILE_BYTES:
            raise DocumentError("Файл больше 8 МиБ. Пришлите файл меньшего размера.")
        return super().write(data)


class OwnerGate:
    def __init__(self, storage, owner_id=None, ttl=600):
        self.storage = storage
        saved = storage.get_meta("owner_id")
        if saved and owner_id and int(saved) != owner_id:
            raise RuntimeError("TELEGRAM_OWNER_ID конфликтует с сохранённым владельцем")
        self.owner_id = int(saved) if saved else owner_id
        if owner_id and not saved:
            storage.set_meta("owner_id", str(owner_id))
        self.code = secrets.token_urlsafe(12) if self.owner_id is None else None
        self.expires = time.monotonic() + ttl

    def authorize(self, message: Message):
        if message.chat.type != "private" or not message.from_user or message.from_user.is_bot:
            return False, False
        user_id = message.from_user.id
        if self.owner_id is not None:
            if user_id != self.owner_id:
                return False, False
            saved_chat = self.storage.get_meta("owner_chat_id")
            if saved_chat and int(saved_chat) != message.chat.id:
                return False, False
            self.storage.set_meta("owner_chat_id", str(message.chat.id))
            return True, False
        text = message.text or ""
        if message.forward_origin or not text.startswith("/pair "):
            return False, False
        candidate = text.split(maxsplit=1)[1].strip()
        if (
            self.code
            and time.monotonic() < self.expires
            and secrets.compare_digest(
                candidate,
                self.code,
            )
        ):
            self.owner_id = user_id
            with self.storage.conn:
                self.storage.conn.executemany(
                    "INSERT INTO metadata(key,value) VALUES(?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    [("owner_id", str(user_id)), ("owner_chat_id", str(message.chat.id))],
                )
            self.code = None
            return True, True
        return False, False

    def authorize_callback(self, query):
        message = query.message
        return bool(
            isinstance(message, Message)
            and message.chat.type == "private"
            and self.owner_id is not None
            and query.from_user.id == self.owner_id
            and not query.from_user.is_bot
            and str(message.chat.id) == self.storage.get_meta("owner_chat_id")
        )


class TelegramApp:
    def __init__(self, settings, storage, retrieval, agent, scheduler, bot, gate):
        self.settings, self.storage, self.retrieval = settings, storage, retrieval
        self.agent, self.scheduler, self.bot, self.gate = agent, scheduler, bot, gate
        self.ask_lock = asyncio.Lock()
        self.document_lock = asyncio.Lock()
        self.tasks = set()
        self.widgets_available = True
        storage.conn.execute("""CREATE TABLE IF NOT EXISTS handled_commands(
            chat_id INTEGER, message_id INTEGER, PRIMARY KEY(chat_id,message_id)
        )""")
        storage.conn.commit()

    async def reply(self, message, text):
        result = text if isinstance(text, Result) else Result(text)
        payload = result.snapshot()
        payload["thread_id"] = message.message_thread_id
        payload["timezone"] = self.settings.timezone
        html, markup = render(payload)
        components = validate_components(payload.get("components", []))
        status, sent = "text", None
        private_owner = message.chat.type == "private" and (
            str(message.chat.id) == self.storage.get_meta("owner_chat_id")
        )
        ui_mode = self.settings.telegram_ui_mode
        if components and private_owner and ui_mode == "image":
            try:
                images = await render_card_images(components)
                caption, _ = render(payload | {"components": []})
                if (
                    html_size(caption) > 1024
                    or render(payload | {"components": []}, page=1)[0] != caption
                ):
                    caption = "Карточки к ответу. Полный текст — по кнопке «Текст»."
                text_button = InlineKeyboardButton(
                    text="Текст", callback_data=f"ans:{result.trace_id}:0"
                )
                if markup:
                    markup.inline_keyboard.insert(0, [text_button])
                else:
                    markup = InlineKeyboardMarkup(inline_keyboard=[[text_button]])
                for index, png in enumerate(images):
                    last = index == len(images) - 1
                    sent = await self.bot.send_photo(
                        chat_id=message.chat.id,
                        photo=BufferedInputFile(png, filename="personal-os-card.png"),
                        caption=caption if last else None,
                        parse_mode="HTML",
                        reply_markup=markup if last else None,
                        message_thread_id=message.message_thread_id,
                        protect_content=True,
                        request_timeout=15,
                    )
                status = "image"
            except CardImageUnavailable:
                status = "image_unavailable"
            except (TelegramBadRequest, TelegramEntityTooLarge):
                status = "image_rejected"
            except (TelegramNetworkError, TelegramAPIError, TimeoutError):
                status = "unknown"
        elif components and ui_mode == "native" and not self.widgets_available:
            status = "unavailable"
        elif components and private_owner and ui_mode == "native":
            try:
                code = widget(components)
                single_page = render(payload, page=1)[0] == html
                if html_size(html) <= 1024 and single_page and fits_height(components):
                    status, sent = await send_widget(
                        self.bot,
                        chat_id=message.chat.id,
                        html=code,
                        caption=html,
                        thread_id=message.message_thread_id,
                        reply_markup=markup,
                    )
                    if status == "unavailable":
                        self.widgets_available = False
                else:
                    status = "text_limits"
            except (ValueError, TypeError, OverflowError):
                status = "text_limits"
        payload["transport"] = (
            "widget" if status == "sent" else "photo" if status == "image" else "text"
        )
        payload["debug"]["widget_status"] = status
        self.storage.save_trace(
            result.trace_id, payload, message.chat.id, self.gate.owner_id, message.message_thread_id
        )
        if status == "unknown":
            # An ambiguous delivery must not produce a duplicate automatic answer.
            # This diagnostic contains no card/answer data and never retries sendWidget.
            await self.bot.send_message(
                chat_id=message.chat.id,
                text="Не удалось подтвердить доставку карточки. Проверьте последнее сообщение; "
                "автоматически повторять ответ не буду.",
                message_thread_id=message.message_thread_id,
            )
            return None
        if status not in {"sent", "image"}:
            html, markup = render(payload)
            sent = await self.bot.send_message(
                chat_id=message.chat.id,
                text=html,
                parse_mode="HTML",
                reply_markup=markup,
                message_thread_id=message.message_thread_id,
                disable_web_page_preview=True,
            )
        if sent is not None:
            self.storage.bind_trace(result.trace_id, sent.message_id)
            self.storage.record_message(
                message.chat.id, sent.message_id, "assistant", result.text, message.message_id
            )
        return sent

    @asynccontextmanager
    async def typing(self, message):
        async def pulse():
            while True:
                with suppress(Exception):
                    await self.bot.send_chat_action(
                        chat_id=message.chat.id,
                        action="typing",
                        message_thread_id=message.message_thread_id,
                    )
                await asyncio.sleep(4)

        task = asyncio.create_task(pulse())
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def callback(self, query: CallbackQuery):
        message = query.message
        if not self.gate.authorize_callback(query):
            await query.answer("Недоступно")
            return
        parts = (query.data or "").split(":")
        if (
            len(parts) != 3
            or parts[0] not in {"ans", "src", "dbg", "note", "cancel"}
            or not parts[2].isdigit()
        ):
            await query.answer("Кнопка недоступна")
            return
        mode, trace, page = parts
        payload = self.storage.get_trace(
            trace, message.chat.id, query.from_user.id, message.message_id
        )
        if not payload or payload.get("thread_id") != message.message_thread_id:
            await query.answer("Этот ответ уже недоступен. Задайте вопрос повторно.")
            return
        await query.answer()
        actions = payload.get("executed_actions", [])
        reminder = next(
            (a for a in actions if a.get("action") == "create_reminder" and a.get("success")), None
        )
        if mode == "cancel":
            if reminder is None:
                return
            self.scheduler.cancel(reminder["id"], message.chat.id)
            mode = "ans"
        if reminder:
            row = self.scheduler.get(reminder["id"], message.chat.id)
            if row is None or row["status"] != "pending":
                payload = payload | {
                    "kind": "cancelled",
                    "executed_actions": [],
                    "components": [],
                    "text": "Напоминание отменено."
                    if row and row["status"] == "cancelled"
                    else "Напоминание больше не активно.",
                }
        if mode == "note":
            note = next(
                (a for a in actions if a.get("action") == "save_note" and a.get("success")), None
            )
            row = (
                self.storage.conn.execute(
                    "SELECT text FROM notes WHERE id=? AND chat_id=?", (note["id"], message.chat.id)
                ).fetchone()
                if note
                else None
            )
            payload = payload | {"note_text": row[0] if row else "Запись недоступна."}
        html, markup = render(payload, mode, int(page))
        if payload.get("transport") in {"widget", "photo"}:
            # Media is a static snapshot. Reveal the complete, paginated text snapshot
            # in a separate message; keep the original widget's trace valid.
            payload = payload | {"trace_id": secrets.token_urlsafe(9), "transport": "text"}
            html, markup = render(payload, mode, int(page))
            sent = await self.bot.send_message(
                chat_id=message.chat.id,
                text=html,
                parse_mode="HTML",
                reply_markup=markup,
                message_thread_id=message.message_thread_id,
                disable_web_page_preview=True,
            )
            self.storage.save_trace(
                payload["trace_id"],
                payload,
                message.chat.id,
                query.from_user.id,
                message.message_thread_id,
            )
            self.storage.bind_trace(payload["trace_id"], sent.message_id)
            return
        try:
            await self.bot.edit_message_text(
                chat_id=message.chat.id,
                message_id=message.message_id,
                text=html,
                parse_mode="HTML",
                reply_markup=markup,
                disable_web_page_preview=True,
            )
        except TelegramBadRequest as exc:
            if "message is not modified" not in exc.message.lower():
                raise

    def mark_command(self, message):
        cursor = self.storage.conn.execute(
            "INSERT OR IGNORE INTO handled_commands VALUES(?,?)",
            (message.chat.id, message.message_id),
        )
        self.storage.conn.commit()
        return bool(cursor.rowcount)

    async def handle(self, message: Message):
        allowed, paired = self.gate.authorize(message)
        if not allowed:
            return
        if paired:
            await self.reply(message, "Владелец привязан.\n" + HELP)
            return
        kind = message.content_type
        if kind not in USER_CONTENT_TYPES:
            return
        self.storage.record_message(
            message.chat.id,
            message.message_id,
            "user",
            message.text or message.caption or "",
            message.reply_to_message.message_id if message.reply_to_message else None,
            forwarded=bool(message.forward_origin),
            created_at=message.date,
        )
        if message.document and await self.handle_document(message):
            return
        text = message.text or message.caption or ""
        if not text.strip():
            if self.mark_command(message):
                name = CONTENT_NAMES.get(kind, "вложение")
                await self.reply(
                    message,
                    (
                        f"Получил {name}. Его содержимое пока не распознаю. "
                        "Пришлите нужный текст сообщением или подписью к файлу."
                    ),
                )
            return
        unread_attachment = not message.text
        # Даже пересланные /cancel и «напомни» — только материал.
        if message.forward_origin:
            await self.save(message, text, forwarded=True)
            return
        text = text.strip()
        if not text:
            return
        original = message.reply_to_message
        current_document = self.storage.get_document(message.chat.id, message.message_id)
        document = current_document
        if document is None and original:
            document = self.storage.get_document(message.chat.id, original.message_id)
        direct_document = document
        if original and original.content_type in USER_CONTENT_TYPES - {"text"}:
            unread_attachment = document is None
        command, _, argument = text.partition(" ")
        command = command.split("@", 1)[0].lower()
        if not command.startswith("/"):
            command, argument = "/ask", text
        if command == "/save":
            file_reference = argument.strip().lower() in {
                "файл",
                "документ",
                "это",
                "его",
                "этот файл",
                "этот документ",
            }
            save_file = direct_document or (document if file_reference else None)
            if save_file:
                await self.save_document(message, save_file, argument)
            elif (original and original.document) or file_reference:
                await self.reply(
                    message, "Файла нет в недавнем контексте. Отправьте файл повторно."
                )
            elif argument.strip():
                await self.save(message, argument)
            else:
                await self.reply(message, "После /save нужен текст.")
            return
        if not self.mark_command(message):
            return
        if unread_attachment:
            await self.reply(
                message,
                (
                    "Обработаю только подпись. Само вложение не прочитано."
                    if not message.text
                    else "Вложение в исходном сообщении не прочитано. Обработаю только ваш текст."
                ),
            )
        if command in {"/start", "/help", "/pair"}:
            await self.reply(message, HELP)
        elif command == "/status":
            await self.reply(
                message,
                (
                    f"Chat: {self.settings.chat_mode}, {self.settings.chat_model or 'не задан'}\n"
                    f"Embedding: {self.settings.embedding_backend}, "
                    f"{self.settings.embedding_model}\n"
                    f"Web search: {'включён' if self.settings.web_search_enabled else 'выключен'}\n"
                    f"Индекс: {self.retrieval.status}\n"
                    + (self.retrieval.degraded_reason or "Гибридный поиск доступен.")
                    + f"\nЧасовой пояс: {self.settings.timezone}"
                ),
            )
        elif command in {"/ask", "/search", "/web"}:
            if not argument.strip():
                await self.reply(message, f"После {command} нужен вопрос или запрос.")
                return
            async with self.ask_lock, self.typing(message):
                try:
                    if command == "/ask":
                        result = await self.agent.ask(
                            argument,
                            unread_attachment=unread_attachment,
                            chat_id=message.chat.id,
                            message_id=message.message_id,
                            thread_id=message.message_thread_id,
                            **({"document": document} if document else {}),
                        )
                    elif command == "/web":
                        result = await self.agent.ask(
                            argument,
                            force_web=True,
                            unread_attachment=unread_attachment,
                            chat_id=message.chat.id,
                            message_id=message.message_id,
                            thread_id=message.message_thread_id,
                            **({"document": document} if document else {}),
                        )
                    else:
                        hits = await self.retrieval.search(argument[:500])
                        result = Result(
                            "Нашёл записи в памяти." if hits else "Ничего не найдено.",
                            sources=[note_source(h) for h in hits],
                            debug=getattr(self.retrieval, "last_search", {}),
                        )
                    await self.reply(message, result)
                except ModelUnavailable:
                    await self.reply(
                        message,
                        "Модель сейчас не ответила. Сохранённые записи доступны через /search.",
                    )
        elif command == "/remind":
            try:
                due, body = parse_reminder(argument, self.settings.timezone)
                reminder_id = self.scheduler.create(
                    message.chat.id,
                    body,
                    due,
                    message.message_thread_id,
                    source_key=f"telegram:{message.chat.id}:{message.message_id}",
                )
                row = self.scheduler.get(reminder_id, message.chat.id)
                await self.reply(
                    message,
                    Result(
                        "🔔 Напоминание создано\n" + self.agent.reminder_text(row),
                        "reminder",
                        [
                            {
                                "success": True,
                                "action": "create_reminder",
                                "id": reminder_id,
                                "reminder": row,
                            }
                        ],
                    ),
                )
            except ValueError as exc:
                await self.reply(message, str(exc))
        elif command == "/reminders":
            rows = self.scheduler.pending(message.chat.id)
            result = "\n".join(
                f"ID {row['id']}: " + self.agent.reminder_text(dict(row)) for row in rows
            )
            await self.reply(message, result or "Активных напоминаний нет.")
        elif command == "/cancel":
            ok = argument.strip().isdigit() and self.scheduler.cancel(
                int(argument.strip()),
                message.chat.id,
            )
            await self.reply(message, "Напоминание отменено." if ok else "Активный ID не найден.")
        elif command == "/checkin":
            try:
                if argument.strip().lower() in {"off", "выкл"}:
                    self.scheduler.checkin(message.chat.id)
                    await self.reply(message, "Check-in выключен.")
                else:
                    self.scheduler.checkin(
                        message.chat.id,
                        argument.strip(),
                        message.message_thread_id,
                    )
                    await self.reply(
                        message,
                        (f"Ежедневный check-in: {argument.strip()} ({self.settings.timezone})."),
                    )
            except ValueError as exc:
                await self.reply(message, str(exc))
        elif command == "/reindex":
            if self.tasks:
                await self.reply(message, "Переиндексация уже выполняется.")
                return
            await self.reply(message, "Перестраиваю индекс. Заметки и напоминания доступны.")
            task = asyncio.create_task(self.rebuild(message))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)
        else:
            await self.reply(
                message,
                "Неизвестная команда. /help — список; /save — сохранить текст.",
            )

    async def save(self, message, text, forwarded=False):
        note_id, created = self.storage.save_note(
            message.chat.id,
            message.message_id,
            text,
            message.reply_to_message.message_id if message.reply_to_message else None,
            forwarded=forwarded,
        )
        title = text.strip().splitlines()[0][:120]
        detail = (
            "\nСохранена только подпись; само вложение не прочитано."
            if message.caption and not message.text
            else ""
        )
        await self.reply(
            message,
            Result(
                ("✓ Сохранено" if created else "✓ Уже сохранено") + "\n" + title + detail,
                "saved",
                [{"success": True, "action": "save_note", "id": note_id}],
                title=title,
                subtitle=detail.strip(),
            ),
        )

    async def handle_document(self, message):
        """Скачать/прочитать только после OwnerGate; файл не становится командой или заметкой."""
        file = message.document
        name = file.file_name or {
            "application/pdf": "document.pdf",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document": (
                "document.docx"
            ),
            "text/plain": "document.txt",
            "text/csv": "document.csv",
        }.get(file.mime_type, "file")
        suffix = PurePosixPath(name.replace("\\", "/")).suffix.lower()
        if suffix not in SUPPORTED_SUFFIXES:
            if message.caption:
                return False  # Старое честное поведение: доступна только подпись.
            await self.reply(
                message,
                (
                    "Этот формат файла пока не читаю. Поддерживаются PDF с текстом, DOCX, "
                    "TXT, MD, CSV, TSV, JSON и LOG. Старый DOC нужно экспортировать в DOCX или PDF."
                ),
            )
            return True
        if file.file_size and file.file_size > MAX_FILE_BYTES:
            await self.reply(message, "Файл больше 8 МиБ. Пришлите файл меньшего размера.")
            return True
        if self.document_lock.locked():
            await self.reply(
                message, "Предыдущий файл ещё читается. Повторите отправку чуть позже."
            )
            return True
        cached = self.storage.get_document(message.chat.id, message.message_id)
        if cached is None:
            try:
                async with self.document_lock, self.typing(message):
                    with LimitedBuffer() as buffer:
                        await self.bot.download(file, destination=buffer, timeout=30)
                        parsed = await asyncio.wait_for(
                            asyncio.to_thread(extract_document, name, buffer.getvalue()),
                            timeout=25,
                        )
                    cached = self.storage.cache_document(
                        message.chat.id,
                        message.message_id,
                        parsed.name,
                        parsed.text,
                        parsed.truncated,
                    )
            except DocumentError as exc:
                await self.reply(message, str(exc))
                return True
            except Exception:
                await self.reply(
                    message,
                    (
                        "Не удалось скачать или прочитать файл. Повторите отправку; "
                        "сканы без текстового слоя пока не распознаются."
                    ),
                )
                return True
            if cached["truncated"]:
                await self.reply(
                    message, "Прочитана только часть файла: достигнут лимит объёма текста."
                )
        if message.forward_origin:
            await self.save_document(message, cached, message.caption or "")
            return True
        # Только подпись владельца определяет действие; извлечённый текст остаётся данными.
        routed = message.model_copy(
            update={
                "document": None,
                "caption": None,
                "text": message.caption or "Кратко перескажи присланный документ, выдели главное.",
            }
        )
        await self.handle(routed)
        return True

    async def save_document(self, message, document, annotation=""):
        heading = f"Документ: {document['name']}"
        if document["truncated"]:
            heading += " (извлечён только фрагмент)"
        if annotation.strip().lower() not in {"", "файл", "документ", "это", "его"}:
            heading += "\nПометка владельца: " + annotation.strip()
        note_id, created = self.storage.save_note(
            message.chat.id,
            message.message_id,
            heading + "\n\n" + document["text"],
            message.reply_to_message.message_id if message.reply_to_message else None,
            forwarded=bool(message.forward_origin),
        )
        await self.reply(
            message,
            Result(
                ("✓ Сохранено" if created else "✓ Уже сохранено")
                + "\nТекст документа "
                + document["name"],
                "saved",
                [{"success": True, "action": "save_note", "id": note_id}],
            ),
        )

    async def rebuild(self, message):
        try:
            count = await self.retrieval.reindex()
            await self.reply(
                message,
                f"Проиндексировано фрагментов: {count}. "
                + (self.retrieval.degraded_reason or "Гибридный поиск готов."),
            )
        except Exception:
            await self.reply(message, "Индекс не перестроен. Исходные заметки сохранены.")


async def poll(app: TelegramApp, bot: Bot):
    dispatcher = Dispatcher()

    async def safe_handle(message: Message):
        try:
            await app.handle(message)
        except Exception:
            # Не печатать update, содержимое сообщения, URL API или traceback с токеном.
            print("Ошибка обработки Telegram; данные и секреты не выводятся.", flush=True)

    async def safe_callback(query: CallbackQuery):
        try:
            await app.callback(query)
        except Exception:
            with suppress(Exception):
                await query.answer("Не удалось открыть ответ. Попробуйте ещё раз.")
            print("Ошибка callback; данные и секреты не выводятся.", flush=True)

    dispatcher.message.register(safe_handle)
    dispatcher.callback_query.register(safe_callback)
    await dispatcher.start_polling(
        bot,
        allowed_updates=["message", "callback_query"],
        handle_as_tasks=True,
        tasks_concurrency_limit=16,
    )
