# Generative UI — материалы и контракт

Это каталог визуальных референсов и актуальных контрактов работающего UI Engine.
Завершённое задание на реализацию и инструкции импорта удалены из рабочего дерева;
исходный комплект сохранён в истории Git, коммит `bcebf43`.

| Материал | Для чего нужен |
|---|---|
| [CONTRACT.md](CONTRACT.md) | Схемы 12 типов, композиция, расчёты и ограничения доказательности |
| [TELEGRAM.md](TELEGRAM.md) | Текущие режимы PNG/native/text, кнопки, лимиты и доставка |
| [ui-preview.html](ui-preview.html) | Исходная браузерная галерея, светлая/тёмная тема |
| [components.json](examples/components.json) | Демонстрационные payload всех 12 типов; fixtures в pytest |
| [composite.json](examples/composite.json) | Демонстрация композиции из трёх компонентов |
| [render_widgets.py](reference/render_widgets.py) | Исходный Python-референс, на основе которого создан runtime |
| [send_widget_example.py](reference/send_widget_example.py) | Исходный пример прямого Bot API, не текущий transport |
| [build_preview.py](reference/build_preview.py) | Генератор исходной HTML-галереи из reference и examples |

Галерею можно открыть локально в браузере. Она не является интерфейсом Telegram и не
подтверждает возможность sendWidget. Числа, темы и источники примеров вымышлены;
не импортировать их в личную память.

Runtime находится в [widgets.py](../../src/personal_ai/widgets.py),
[widget_images.py](../../src/personal_ai/widget_images.py) и
[widget_transport.py](../../src/personal_ai/widget_transport.py). Python/HTML в `reference/`
остаются исходными примерами, не вторым UI-модулем приложения.
Предыдущие макеты v0.2 в [../v02/](../v02/) также сохранены только как визуальные референсы.
