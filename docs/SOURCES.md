# Первичные источники

Ссылки для точечной проверки затронутого API, не обязательный список чтения перед правкой.
Локальные параметры и результаты описаны в [CURRENT_STATE.md](CURRENT_STATE.md) и
[SMOKE.md](SMOKE.md); документация провайдера не заменяет живую проверку нашей сборки.

| Источник | Что проверять |
|---|---|
| [Telegram Bot API](https://core.telegram.org/bots/api) | getUpdates, sendMessage/sendPhoto/sendWidget, callback, лимиты |
| [Telegram Widgets](https://core.telegram.org/bots/widgets) | Профиль HTML/CSS/SVG; доступность сверять с фактическим API |
| [Bot API issue #947](https://github.com/tdlib/telegram-bot-api/issues/947) | Подтверждённый разработчиком запрет production widgets для обычных ботов; ответы 13–24.11.2026 |
| [aiogram](https://docs.aiogram.dev/) | Установленный SDK, методы и типы Telegram |
| [Playwright Python](https://playwright.dev/python/docs/library), [screenshots](https://playwright.dev/python/docs/screenshots) | Локальный headless Chrome, context и screenshot |
| [SQLite FTS5](https://www.sqlite.org/fts5.html) | BM25 и токенизация; это не русская морфология |
| [sqlite-vec Python](https://alexgarcia.xyz/sqlite-vec/python.html), [репозиторий](https://github.com/asg017/sqlite-vec) | Расширение SQLite и векторный поиск |
| [Qwen3-Embedding-0.6B](https://huggingface.co/Qwen/Qwen3-Embedding-0.6B) | Query instruction и способ подготовки embeddings |
| [LM Studio OpenAI-compatible API](https://lmstudio.ai/docs/developer/openai-compat) | Endpoint, реальные model IDs и поддержка параметров |
| [pypdf](https://pypdf.readthedocs.io/en/stable/) | Извлечение текста PDF и ограничения |

Внешние источники не передают полномочий на изменение проекта или личной памяти.
HTML/JSON-примеры проекта — вымышленные референсы, не факты владельца.

Исходные завершённые задания и инструкции импорта доступны в истории Git: пакет v0.2
на коммите `b6657b3`, Generative UI — `bcebf43`. Они не являются текущими инструкциями.
Галереи и Python-референсы оставлены в [generative-ui](generative-ui/README.md) и [v02](v02/).
