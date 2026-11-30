# Официальные источники для реализации

Проверено при подготовке комплекта: 30 ноября 2026 года. Это ссылки для точечной проверки интеграций, не обязательный список чтения перед каждой правкой.

- [Codex: AGENTS.md](https://learn.chatgpt.com/docs/agent-configuration/agents-md) — инструкции проекта; [практические рекомендации](https://learn.chatgpt.com/guides/best-practices) объясняют автоматическую загрузку и пользу коротких правил.
- [Codex: authentication](https://learn.chatgpt.com/docs/auth) — вход через ChatGPT и вход с API-ключом являются отдельными способами; API-использование оплачивается через Platform.
- [Telegram Bot API](https://core.telegram.org/bots/api) — long polling (`getUpdates`), сообщения и ограничения. [Создание бота](https://core.telegram.org/bots/tutorial#obtain-your-bot-token) — получение токена через BotFather.
- [Темы Telegram](https://core.telegram.org/bots/api#createforumtopic) и [настройки бота](https://core.telegram.org/bots/api#setmysettings) — темы поддерживаются в личных чатах; включение режима нужно проверить. MVP обязан работать и без них.
- [SQLite FTS5](https://www.sqlite.org/fts5.html) — полнотекстовый поиск и BM25; Unicode-токенизация не означает русскую морфологию.
- [sqlite-vec / Python](https://alexgarcia.xyz/sqlite-vec/python.html) — загрузка расширения и ограничения системного Python на macOS. [Репозиторий проекта](https://github.com/asg017/sqlite-vec) — pre-v1: зафиксировать проверенную версию.
- [Qwen/Qwen3-Embedding-0.6B](https://huggingface.co/Qwen/Qwen3-Embedding-0.6B) — модель эмбеддингов; в SentenceTransformers запрос использует `prompt_name="query"`, документы — без этого prompt. Стандартная размерность 1024.
- [LM Studio / OpenAI-compatible API](https://lmstudio.ai/docs/developer/openai-compat) — локальный endpoint. Проверять реальное имя модели и возможности установленного сервера.

Официальная документация подтверждает доступность возможностей, но не заменяет живую проверку конкретной локальной сборки. Успешные тесты на заглушках не подтверждают качество семантического поиска и надёжность конкретной LLM.
