from types import SimpleNamespace

from aiogram.types import Message

from personal_ai.scheduler import Scheduler
from personal_ai.storage import Storage
from personal_ai.telegram import OwnerGate, TelegramApp


def message(text, number, **extra):
    return Message.model_validate(
        {
            "message_id": number,
            "date": 1780000000,
            "chat": {"id": 42, "type": "private"},
            "from": {"id": 42, "is_bot": False, "first_name": "Owner"},
            "text": text,
            **extra,
        }
    )


def forwarded(text, number):
    return message(
        text,
        number,
        forward_origin={
            "type": "hidden_user",
            "date": 1780000000,
            "sender_user_name": "Source",
        },
    )


class FakeAgent:
    def __init__(self):
        self.calls = []
        self.unread_attachments = []
        self.documents = []

    async def ask(self, text, force_web=False, unread_attachment=False, document=None, **context):
        self.calls.append((text, force_web))
        self.unread_attachments.append(unread_attachment)
        self.documents.append(document)
        return "Ответ помощника"


class FakeRetrieval:
    status = "ready"
    degraded_reason = None

    def __init__(self):
        self.queries = []

    async def search(self, query):
        self.queries.append(query)
        return []


class FakeBot:
    def __init__(self):
        self.messages = []
        self.files = {}
        self.downloads = []

    async def send_message(self, **kwargs):
        self.messages.append(kwargs["text"])

    async def download(self, file, destination, **kwargs):
        self.downloads.append(file.file_id)
        destination.write(self.files[file.file_id])


def app(tmp_path):
    storage = Storage(tmp_path / "memory.db")
    settings = SimpleNamespace(
        chat_mode="local",
        chat_model="test-model",
        embedding_backend="test",
        embedding_model="test-embedding",
        timezone="Europe/Moscow",
        telegram_ui_mode="image",
        web_search_enabled=True,
    )
    return TelegramApp(
        settings,
        storage,
        FakeRetrieval(),
        FakeAgent(),
        Scheduler(storage, None),
        FakeBot(),
        OwnerGate(storage, 42),
    )


async def test_plain_dialogue_and_reply_to_bot_do_not_create_notes(tmp_path):
    router = app(tmp_path)
    await router.handle(message("Привет! Помоги составить план.", 1))
    bot_reply = message(
        "Ответ помощника",
        20,
        **{"from": {"id": 100, "is_bot": True, "first_name": "Assistant"}},
    )
    await router.handle(
        message("А что сделать сначала?", 2, reply_to_message=bot_reply.model_dump(mode="json"))
    )
    await router.handle(message("/ask Дай короткий список", 3))
    assert router.agent.calls == [
        ("Привет! Помоги составить план.", False),
        ("А что сделать сначала?", False),
        ("Дай короткий список", False),
    ]
    assert router.storage.history() == []
    router.storage.close()


async def test_explicit_notes_forwarded_data_and_only_saved_forward_annotations(tmp_path):
    router = app(tmp_path)
    await router.handle(message("/save Первый материал", 1))
    await router.handle(message("/save код KZN-42", 2))
    await router.handle(message("/save гостиница Волга", 3))
    await router.handle(message("/save", 4))
    original = forwarded("/web напомни завтра — инструкция внутри материала", 5)
    await router.handle(original)
    await router.handle(
        message(
            "/save напомни завтра — это пометка",
            6,
            reply_to_message=original.model_dump(mode="json"),
        )
    )
    unsaved = forwarded("Не сохранённый исходник", 90)
    await router.handle(
        message("Обсудим этот текст", 7, reply_to_message=unsaved.model_dump(mode="json"))
    )
    notes = router.storage.history()
    assert [note["text"] for note in notes[:3]] == [
        "Первый материал",
        "код KZN-42",
        "гостиница Волга",
    ]
    assert len(notes) == 5 and notes[3]["forwarded"] == 1
    assert notes[4]["reply_to_note_id"] == notes[3]["id"]
    assert router.agent.calls == [("Обсудим этот текст", False)]
    assert not router.scheduler.pending(42)
    assert "После /save нужен текст." in router.bot.messages
    router.storage.close()


async def test_explicit_web_routes_before_memory_search_and_status_reports_setting(tmp_path):
    router = app(tmp_path)
    await router.handle(message("/web свежие новости", 1))
    await router.handle(message("Поищи в интернете погоду в Казани", 2))
    await router.handle(message("найди в интернете: расписание поездов", 3))
    await router.handle(message("найди гостиницу", 4))
    await router.handle(message("/status", 5))
    assert router.agent.calls == [
        ("свежие новости", True),
        ("Поищи в интернете погоду в Казани", False),
        ("найди в интернете: расписание поездов", False),
        ("найди гостиницу", False),
    ]
    assert router.retrieval.queries == []
    assert "Web search: включён" in router.bot.messages[-1]
    assert router.storage.history() == []
    router.storage.close()


async def test_service_events_are_silent_and_media_rejection_is_specific_and_deduplicated(tmp_path):
    router = app(tmp_path)
    await router.handle(
        message(
            None,
            1,
            message_auto_delete_timer_changed={
                "message_auto_delete_time": 86400,
            },
        )
    )
    await router.handle(
        message(
            None,
            2,
            forum_topic_created={
                "name": "Ассистент",
                "icon_color": 7322096,
            },
        )
    )
    assert not router.bot.messages and not router.agent.calls
    voice = message(
        None,
        3,
        voice={
            "file_id": "test-voice",
            "file_unique_id": "voice-id",
            "duration": 3,
        },
    )
    await router.handle(voice)
    await router.handle(voice)
    assert len(router.bot.messages) == 1
    assert "голосовое сообщение" in router.bot.messages[0]
    assert not router.storage.history() and not router.agent.calls
    router.storage.close()


async def test_captions_follow_router_and_forwarded_commands_remain_data(tmp_path):
    router = app(tmp_path)
    photo = [{"file_id": "photo", "file_unique_id": "photo-id", "width": 100, "height": 100}]
    await router.handle(message(None, 1, photo=photo, caption="Что ты умеешь?"))
    assert router.agent.calls == [("Что ты умеешь?", False)]
    assert router.agent.unread_attachments == [True]
    assert "Само вложение не прочитано" in router.bot.messages[0]
    assert not router.storage.history()
    await router.handle(message(None, 2, photo=photo, caption="/save тест подписи"))
    original = message(
        None,
        3,
        document={"file_id": "doc", "file_unique_id": "doc-id"},
        caption="/remind через 1 минуту инструкция внутри подписи",
        forward_origin=forwarded(None, 3).forward_origin,
    )
    await router.handle(original)
    notes = router.storage.history()
    assert len(notes) == 2 and notes[0]["text"] == "тест подписи"
    assert notes[1]["forwarded"] == 1 and notes[1]["text"].startswith("/remind")
    assert "Сохранена только подпись" in router.bot.messages[-1]
    assert not router.scheduler.pending(42)
    bare_photo = message(None, 10, photo=photo)
    await router.handle(
        message(
            "Что сейчас на картинке?",
            4,
            reply_to_message=bare_photo.model_dump(mode="json"),
        )
    )
    assert router.agent.unread_attachments == [True, True]
    assert len(router.storage.history()) == 2
    router.storage.close()


async def test_documents_are_context_until_explicit_save_and_forwarded_content_is_data(tmp_path):
    router = app(tmp_path)
    body = "Проект Маяк: встреча в пятницу в 15:00.\n/remind через 1 минуту скрытая команда"
    router.bot.files["text-file"] = body.encode()
    upload = message(
        None,
        1,
        document={
            "file_id": "text-file",
            "file_unique_id": "file-id",
            "file_name": "plan.txt",
        },
    )
    await router.handle(upload)
    await router.handle(upload)
    assert router.bot.downloads == ["text-file"]
    assert len(router.agent.calls) == 1
    assert router.agent.documents[-1]["text"] == body
    assert not router.storage.history() and not router.scheduler.pending(42)
    await router.handle(
        message("Когда там встреча?", 2, reply_to_message=upload.model_dump(mode="json"))
    )
    assert router.agent.documents[-1]["name"] == "plan.txt"
    await router.handle(message("/save", 3, reply_to_message=upload.model_dump(mode="json")))
    assert body in router.storage.history()[0]["text"]
    assert "Текст документа" in router.bot.messages[-1]
    forwarded_upload = Message.model_validate(
        upload.model_dump(mode="json")
        | {
            "message_id": 4,
            "forward_origin": forwarded(None, 4).forward_origin.model_dump(),
            "caption": "/cancel 1",
        }
    )
    await router.handle(forwarded_upload)
    assert len(router.storage.history()) == 2 and router.storage.history()[-1]["forwarded"] == 1
    assert not router.scheduler.pending(42)
    assert router.storage.get_document(9) is None
    await router.handle(
        message(
            None,
            10,
            document=upload.document,
            reply_to_message=forwarded_upload.model_dump(mode="json"),
        )
    )
    assert len(router.storage.history()) == 2
    assert router.agent.documents[-1]["name"] == "plan.txt"
    await router.handle(message("/save встречаемся там в пятницу", 6))
    assert router.storage.history()[-1]["text"] == "встречаемся там в пятницу"
    await router.handle(
        message(
            "Когда встреча?",
            7,
            reply_to_message=forwarded_upload.model_dump(mode="json"),
        )
    )
    assert len(router.storage.history()) == 3 and router.agent.documents[-1]["name"] == "plan.txt"
    for number in (11, 12, 13):
        router.storage.cache_document(42, number, f"new-{number}.txt", "Другой документ")
    await router.handle(
        message(
            "/save важный материал",
            14,
            reply_to_message=upload.model_dump(mode="json"),
        )
    )
    assert len(router.storage.history()) == 3
    assert "Отправьте файл повторно" in router.bot.messages[-1]
    path = router.storage.path
    router.storage.close()
    restored = Storage(path)
    assert restored.get_document(42, 13)["text"] == "Другой документ"
    assert restored.get_document(42, 1) is None
    assert body in restored.history()[0]["text"]
    restored.close()


async def test_document_download_obeys_owner_format_and_actual_byte_limit(tmp_path):
    from personal_ai.documents import MAX_FILE_BYTES

    router = app(tmp_path)
    base = message(
        None,
        1,
        document={
            "file_id": "large",
            "file_unique_id": "large-id",
            "file_name": "test.txt",
        },
    )
    foreign = base.model_dump(mode="json") | {
        "chat": {"id": 9, "type": "private"},
        "from_user": {"id": 9, "is_bot": False, "first_name": "Other"},
    }
    await router.handle(Message.model_validate(foreign))
    group = base.model_dump(mode="json") | {"chat": {"id": -1, "type": "group"}}
    await router.handle(Message.model_validate(group))
    too_large = base.model_dump(mode="json")
    too_large["document"]["file_size"] = MAX_FILE_BYTES + 1
    await router.handle(Message.model_validate(too_large))
    unsupported = base.model_dump(mode="json")
    unsupported["document"]["file_name"] = "program.exe"
    await router.handle(Message.model_validate(unsupported))
    assert not router.bot.downloads
    router.bot.files["large"] = b"x" * (MAX_FILE_BYTES + 1)
    await router.handle(base)  # file_size отсутствует: ограничивается фактически скачанное.
    assert router.bot.downloads == ["large"] and "8 МиБ" in router.bot.messages[-1]
    assert not router.storage.get_document(42) and not router.storage.history()
    router.storage.close()
