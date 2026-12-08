# Python baseline: карта подсистем и зависимостей

Эталон `1d137e2da8e8ede685e4194e6a45670ecd29a3a5`, версия 0.6.0. Вход: `PYTHONPATH=src python -m full_cycle_app`. Фактически GUI пока не запущен. Приложение вызывает prepare_runtime_environment до импорта GUI, применяет pending restore, проверяет защитный снимок, открывает MainWindow, затем записывает готовность и запускает отложенный backup. FULL_CYCLE_DATA_DIR должен оканчиваться на каталог data.

## Каталоги (число Python-файлов / строки)
| Каталог | Python | Строки |
|---|---:|---:|
| translation | 146 | 46790 |
| sources | 104 | 23694 |
| _vendor | 49 | 17244 |
| ui | 23 | 8995 |
| projects | 35 | 7365 |
| rulate | 25 | 6090 |
| quality | 18 | 5908 |
| boosty | 18 | 5853 |
| statistics | 24 | 5716 |
| integrations | 19 | 4458 |
| advertising | 14 | 3507 |
| linked_network | 7 | 3156 |
| publishing | 10 | 2779 |
| books | 8 | 2054 |
| storage | 12 | 1760 |
| common | 9 | 1621 |
| erolate | 6 | 1554 |
| accounts | 6 | 1065 |
| browser | 4 | 973 |
| config | 2 | 846 |
| automation | 4 | 731 |
| app | 2 | 125 |
| resources | 3 | 0 |

Корневые __init__.py/__main__.py: 2 файла, 5 строк. Tests: 261 Python-файл, включая helper, 33534 строки; scripts: 3 файла, 231 строка. Эти числа не являются количеством возможностей.

## Кандидаты зависимостей
Статический анализ импортов вне _vendor:
- GUI: PyQt6.
- Парсинг/HTTP: beautifulsoup4 (bs4), requests, lxml, selectolax, aiohttp, httpx, websockets.
- Browser: playwright, playwright-stealth; дополнительно установить и зафиксировать Chromium.
- Сеть: PySocks (socks), aiohttp-socks.
- Интеграции: fastapi, uvicorn.
- Язык и обработка: jieba, pytz, rapidfuzz, recognizers-text, recognizers-text-number (уточнить совместимость пакетов).
- Метрики: psutil (в common/performance.py предусмотрен fallback).
- Испытания: pytest; source_contracts — локальный helper, не PyPI-зависимость.

Это кандидаты по исходнику, не доказанный полный список runtime requirements: есть отложенные, условные и динамические импорты; встроенный _vendor/websockets имеет собственные зависимости и лицензию. Исходный архив не содержит полного requirements/pyproject. Не подбирать произвольные последние версии как исходные версии. Сначала найти рабочую среду/lock при наличии, затем разрешить совместимый набор, сохранить версии и доказать запуск. Кандидат закреплённого набора зависимостей для двух reviewed batches (68 и 67 cases) — tools/migration/requirements-reviewed.txt.

## Следующая работа
1. Исходный CI: Linux 25 PASS, Windows 24 PASS / 1 FAIL. Повторить расширенные 68 случаев, диагностику восстановления и проверку реестра; разобрать #4.
2. Установить фактический runtime lock (Python, Qt, browser, optional imports); полный collect и контролируемый offline прогон. Все live/платные/публикационные сценарии отдельно классифицировать.
3. Запуск настоящего GUI на синтетических данных. Не использовать реальную пользовательскую базу.
4. Инвентаризировать все 1421 декларацию, включая тесты без исполняемого Qt, привязать к функциям, причинам и применимости.

GUI discovery: `tools/migration/requirements-gui-candidate.txt` — кандидат, точные разрешённые версии сохраняются в pip-freeze артефакте. `python-gui-discovery.yml` проверяет реальный Qt startup на Windows с пустыми данными и отдельный набор Rulate pacing; не считается полной приёмкой GUI.
