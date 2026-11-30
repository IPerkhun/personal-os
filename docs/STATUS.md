# Personal OS — Generative UI · 30.11.2026

## Сделано

- Архив распакован в docs/generative-ui; исходные HTML/Python/JSON сохранены.
- 12 универсальных шаблонов, 0–3 компонента одного ответа, строгая независимая валидация.
- Progress сводится к title/current/total/unit; show_progress и отдельный progress удалены.
- Нет доменных таблиц/tools/роутинга; новый LLM-вызов ради UI не добавлен.
- Python считает проценты/остатки/суммы/done, сверяет числовые входы и сохраняет provenance.
- Неполная/неверная карточка не ломает текст; неизвестный total не дорисовывается.
- sendWidget через SDK; для старого SDK — httpx. Полный текстовый fallback и пагинация.
- Проверены размеры/высота/caption; timeout не вызывает автоматический дубль.
- Источники/debug/actions через прежние owner/trace проверки; произвольные URL/IDs очищены.
- CURRENT_STATE, README и SMOKE обновлены; без зависимостей, миграций и новых сервисов.

## Реально проверено

- Полный Ruff + format + pytest: 49 passed. Независимое ревью, дефекты устранены.
- Все12 fixtures, композиция3 и fallback проверены локально, успешный widget — mock transport.
- Живой Qwen: текст12,9с; progress памяти10,9с; композиция8,8с; неизвестный total6,0с.
- В каждом из4 smoke ровно1LLM; реальный embedding на временной БД: index ready.
- Telegram реально отклонил полный и минимальный sendWidget: INPUT_MEDIA_WIDGET_NOT_ALLOWED.
- Fallback реально отправлен и визуально виден; sources/API-harness работает.
- Новый polling обработал реальный входящий вопрос: progress/1source/1LLM/10,9с.
- UI-click: AXError; отдельный входящий callback владельца не подтверждён.
- .env/личные заметки/факты сохранены; в smoke не записывались демонстрационные fixtures.

## Режимы / ограничения / следующий шаг

- Chat local: qwen/qwen3.8-27b, reasoning low; embedding openai_compatible:
  text-embedding-qwen3-embedding-0.6b; оба http://127.0.0.1:1234/v1, без fallback моделей.
- Нативный HTML widget на текущем endpoint недоступен; фактически активен текстовый UI.
- Смысл/единицы/статусы зависят от LLM; numeric witness не доказывает всю семантику.
- Следующий шаг: при доступности sendWidget — один реальный визуальный smoke CSS/SVG;
  сейчас можно нажать Источники/Назад на существующем ответе. См. docs/SMOKE.md.
- Бот перезапущен: один Python-процесс; Mac должен работать, службы/автозапуска нет.
- Запуск: uv run --no-editable --offline --cache-dir .cache/uv personal-ai run
- Публикация разрешена владельцем: существующий origin/master; без секретов/БД/кешей.
