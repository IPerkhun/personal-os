# Personal OS — PNG Generative UI · 30.11.2026

## Сделано

- 12 универсальных шаблонов и композиция0–3 сохранены, без отдельных LLM для UI.
- Причина native-отказа установлена: Telegram запретил widgets обычным production-ботам.
- Подтверждение maintainer: github.com/tdlib/telegram-bot-api/issues/947, ответы13–24ноября.
- По выбору владельца default TELEGRAM_UI_MODE=image: те же HTML/CSS/SVG → локальные PNG.
- Playwright + установленный Chrome: временный профиль, sandbox, без сети/JS страницы.
- Один PNG либо до3картинок для высокой композиции; размеры/объём проверяются до отправки.
- sendPhoto с caption, «Текст», источниками и прежними проверенными actions.
- Фото/detail связаны отдельными owner/chat/message/thread traces; timeout без дубля.
- Ошибка рендера/подтверждённый отказ возвращают полный текст. native/text режимы сохранены.
- Добавлен только Playwright; нет новых сервисов/таблиц/tools; .env/личная память сохранены.
- CURRENT_STATE, README, SMOKE, .env.example обновлены.

## Реально проверено

- Реальный Chrome: все12fixtures, композиция3, разделение высокой композиции на3PNG.
- PNG графика/композиции визуально просмотрены локально.
- Живой Qwen: progress+line_chart,6147мс,1LLM на временной синтетической БД.
- Telegram реально принял PNG через sendPhoto, с caption/кнопками; source/API-harness OK.
- В UI видны caption/кнопки; фото на снимке белое — содержимое фото в клиенте не подтверждено.
- Native полный/минимальный sendWidget: INPUT_MEDIA_WIDGET_NOT_ALLOWED, не включается настройкой.
- Полный Ruff+format OK.50pytest-сценариев:43прошли в полном запуске; старая test-config
  исправлена,22затронутых прошли повторно; после timeout-поправки15widget-тестов прошли.
- Независимое ревью выполнено. Реальный входящий callback через UI по-прежнему не подтверждён.

## Режимы / запуск / следующий шаг

- UI image(default), статичный светлый PNG; нужен локальный Chrome/Chromium.
- UI_BROWSER_PATH — иной путь; при отсутствии браузера: uv run playwright install chromium.
- Chat local: qwen/qwen3.8-27b, reasoning low; embedding openai_compatible:
  text-embedding-qwen3-embedding-0.6b; оба http://127.0.0.1:1234/v1, без fallback моделей.
- Смысл/единицы/статусы интерпретирует LLM; numeric witness не доказывает всю семантику.
- Следующий шаг: проверить уже отправленную картинку и «Текст»/«Источники» в клиенте.
- Бот перезапущен: один Python-процесс; автозапуска нет, Chrome работает временно для рендера.
- Запуск: uv run --no-editable --offline --cache-dir .cache/uv personal-ai run
