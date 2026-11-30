import argparse
import asyncio
import fcntl
import json
import logging
import os
import sqlite3
from contextlib import contextmanager, nullcontext
from datetime import datetime
from pathlib import Path

from aiogram import Bot

from personal_ai.agent import Agent
from personal_ai.config import Settings
from personal_ai.models import ChatModel, Embedder
from personal_ai.retrieval import Retrieval
from personal_ai.scheduler import Scheduler
from personal_ai.storage import Storage
from personal_ai.telegram import OwnerGate, TelegramApp, poll
from personal_ai.web_search import WebSearch


@contextmanager
def process_lock(path):
    lock = Path(path).with_suffix(".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("Бот уже работает. Сначала остановите текущий процесс.") from None
        yield


async def doctor(settings, storage, embedder):
    result = {
        "sqlite_integrity": storage.conn.execute("PRAGMA integrity_check").fetchone()[0],
        "sqlite_vec": storage.conn.execute("SELECT vec_version()").fetchone()[0],
        "notes": storage.conn.execute("SELECT count(*) FROM notes").fetchone()[0],
        "owner_bound": bool(storage.get_meta("owner_id")),
        "private_chat_bound": bool(storage.get_meta("owner_chat_id")),
        "chat_mode": settings.chat_mode,
        "chat_model": settings.chat_model,
        "telegram_ui_mode": settings.telegram_ui_mode,
        "embedding_backend": settings.embedding_backend,
        "embedding_model": settings.embedding_model,
        "index": Retrieval(storage, embedder).status,
        "web_search": "Bing RSS, без API-ключа" if settings.web_search_enabled else "выключен",
    }
    chat = ChatModel(settings)
    result["chat_reasoning_effort"] = chat.reasoning_effort or "server default"
    for name, client, model in [
        ("chat", chat.transport, settings.chat_model),
        ("embedding", embedder.transport, settings.embedding_model),
    ]:
        if name == "embedding" and settings.embedding_backend == "local":
            result[name + "_api"] = "локальные веса; проверка: personal-ai reindex"
            continue
        try:
            response = await client.client.get("models")
            response.raise_for_status()
            ids = [item["id"] for item in response.json()["data"]]
            result[name + "_api"] = "OK" if model in ids else "модель не найдена в /models"
        except Exception:
            result[name + "_api"] = "недоступно (некоторые провайдеры не поддерживают /models)"
    await chat.close()
    if settings.telegram_bot_token.get_secret_value():
        try:
            async with Bot(settings.telegram_bot_token.get_secret_value()) as bot:
                me = await bot.get_me()
                result["telegram"] = f"OK @{me.username}"
        except Exception:
            result["telegram"] = "API недоступен или токен не принят"
    else:
        result["telegram"] = "нет TELEGRAM_BOT_TOKEN"
    print(json.dumps(result, ensure_ascii=False, indent=2))


async def run(settings, storage, embedder):
    token = settings.telegram_bot_token.get_secret_value()
    if not token:
        raise RuntimeError("Заполните TELEGRAM_BOT_TOKEN в локальном .env")
    gate = OwnerGate(storage, settings.telegram_owner_id)
    if gate.code:
        print(f"Локальная привязка (10 минут): отправьте боту /pair {gate.code}", flush=True)
    model = ChatModel(settings)
    retrieval = Retrieval(storage, embedder)
    stop = asyncio.Event()
    async with Bot(token) as bot:
        me = await bot.get_me()
        print(
            f"Бот @{me.username} запущен; chat={settings.chat_mode}/{settings.chat_model}",
            flush=True,
        )

        async def sender(chat_id, text, thread_id):
            await bot.send_message(chat_id=chat_id, text=text, message_thread_id=thread_id)

        scheduler = Scheduler(storage, sender, settings.timezone)
        web_search = WebSearch(
            settings.web_search_enabled,
            settings.web_search_timeout,
        )
        agent = Agent(storage, retrieval, model, web_search, scheduler)
        if settings.proactive_review_enabled:
            scheduler.reviewer = agent.review
        app = TelegramApp(
            settings,
            storage,
            retrieval,
            agent,
            scheduler,
            bot,
            gate,
        )
        workers = [
            asyncio.create_task(retrieval.run(stop)),
            asyncio.create_task(scheduler.run(stop)),
        ]
        try:
            await poll(app, bot)
        finally:
            stop.set()
            for task in workers + list(app.tasks):
                task.cancel()
            await asyncio.gather(*workers, *app.tasks, return_exceptions=True)
            await model.close()


async def execute(args):
    settings = Settings.load(args.env)
    with (
        process_lock(settings.database_path)
        if args.command
        in {
            "run",
            "reindex",
            "pair-reset",
        }
        else nullcontext()
    ):
        storage = Storage(settings.database_path)
        embedder = Embedder(settings)
        try:
            if args.command == "run":
                await run(settings, storage, embedder)
            elif args.command == "doctor":
                await doctor(settings, storage, embedder)
            elif args.command == "reindex":
                retrieval = Retrieval(storage, embedder)
                count = await retrieval.reindex()
                print(f"Фрагментов: {count}; {retrieval.degraded_reason or 'индекс готов'}")
                if retrieval.status != "ready":
                    return 1
            elif args.command == "backup":
                backup(storage, args.output)
            elif args.command == "pair-reset":
                with storage.conn:
                    storage.conn.execute(
                        "DELETE FROM metadata WHERE key IN ('owner_id','owner_chat_id')",
                    )
                print("Привязка снята локально. Уберите TELEGRAM_OWNER_ID и запустите run.")
        finally:
            await embedder.close()
            storage.close()
    return 0


def backup(storage, output):
    target = Path(
        output or ("backups/personal-ai-" + datetime.now().strftime("%Y%m%d-%H%M%S") + ".sqlite3")
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        raise RuntimeError("Файл копии уже существует; выберите новый путь")
    with sqlite3.connect(target) as destination:
        storage.conn.backup(destination)
    target.chmod(0o600)
    print(f"Резервная копия: {target.resolve()}")


def main():
    os.umask(0o077)
    # aiogram/httpx exceptions may include API URLs; own diagnostics are deliberately terse.
    logging.disable(logging.CRITICAL)
    parser = argparse.ArgumentParser(description="Personal AI")
    parser.add_argument("--env", default=".env")
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ["run", "doctor", "reindex", "pair-reset"]:
        commands.add_parser(command)
    backup = commands.add_parser("backup")
    backup.add_argument("--output")
    args = parser.parse_args()
    try:
        raise SystemExit(asyncio.run(execute(args)))
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        # Pydantic ValidationError may echo a raw secret input; don't print it.
        if isinstance(exc, RuntimeError):
            print(str(exc))
        else:
            print(f"Не удалось выполнить команду ({type(exc).__name__}). Проверьте .env и doctor.")
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
