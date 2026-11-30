# Personal OS v0.2 — 30.11.2026

## Готово

- Baseline текущей рабочей версии: 228f6f3; финальная v0.2 — отдельный локальный коммит.
- До обновления сделана SQLite backup API копия в backups/; .env не менялся.
- В AGENTS.md закреплён ранний MVP: максимум простоты, без обязательной совместимости.
- Активны START_V02.md/docs/v02; прежние START.md/MVP.md остались в Git history.
- Обычный текст обрабатывает LLM; slash-команды работают напрямую при отказе модели.
- Исходные сообщения/ответы, актуальные факты, версии/деактивация, receipts действий.
- Запись и web проверяются отдельно по текущему тексту; forced web удалён.
- Ежедневные/еженедельные расписания, timezone; optional read-only обзор ≤1/день.
- Точный RAG chunk, реальные ранги/метрики; embedding ожидание ≤3 секунд, FTS fallback.
- HTML renderer, typing, источники/debug/назад, пагинация, открытие записи и отмена.
- Callback связан с owner/chat/message/thread/opaque trace; последние 100 snapshots.

## Реально проверено

- Baseline: Ruff + format + pytest — 25 passed.
- Итог: Ruff + format + pytest — 33 passed; 8 новых сценарных тестов, без сети/ключей.
- Независимое read-only ревью: блокирующих багов не найдено.
- Локальный Qwen: 5 → исправление 4 → другие реплики → ответ 4 с источником.
- Локальный Qwen: сохранение URL; Sunday 18:00; без часа — уточнение.
- «Сегодня сходил в зал»: обычный ответ, web 0; один ранний прогон достиг deadline 80 с.
- Реальный Qwen embedding: индекс ready, выдача lexical + semantic с chunk ID.
- Telegram API: HTML send, sources/debug/back edits, повтор, отмена в SQLite — OK.
- Incoming update/callback ACK проверены заглушками; нажатие владельца ещё не наблюдалось.
- Личная БД после применения: integrity_check=ok; прежний бот остановлен, v0.2 запущен.

## Запуск и ограничения

- uv run --no-editable --offline --cache-dir .cache/uv personal-ai run
- Chat: local, qwen/qwen3.8-27b; embedding: openai_compatible,
  text-embedding-qwen3-embedding-0.6b; оба http://127.0.0.1:1234/v1, без fallback.
- Web включён только явно; check-in/LLM-обзор выключены; служба/автозапуск не создавались.
- LLM иногда медленная/ошибается; JSON repair/deadline не гарантируют качество.
- Нет OCR/голоса/проектов/топиков; RSS может не подтвердить ответ; Mac должен работать.
- Оставшийся ручной smoke владельца: docs/SMOKE.md; новых ключей не требуется. Push не делали.
