# M01/M02 — четвёртый пакет (2026-12-08)

Эталон: `1d137e2da8e8ede685e4194e6a45670ecd29a3a5`. Исходные тесты и приложение не изменены.

## CI
- [48045606167](https://github.com/Lalalalendia/fuul/actions/runs/48045606167): Linux initial 68 PASS; Windows initial 67 PASS, 1 FAIL (исходный restore test WinError 5). Обе партии batch3 остановились при collection: отсутствовал pytz. Registry check успешно завершён во всех четырёх jobs. На Windows закрытое соединение восстанавливается, открытое воспроизводит отказ с сохранённым marker, повтор после close PASS. Инъекция отказа второй БД воспроизводит mixed generation на обеих ОС. [#4](https://github.com/Lalalalendia/fuul/issues/4) остаётся открытой до согласования семантики recovery и проверки реального startup.
- [48045606483](https://github.com/Lalalalendia/fuul/actions/runs/48045606483): Windows CPython 3.13.5, PyQt6/Qt 6.12.1; pip check success; empty-profile GUI probe и 5 Rulate pacing cases PASS. GUI probe проверяет видимое главное окно, tabs, SQLite, сохранение screenshot, exit. Скриншот находится в CI artifact; визуальное содержание не инспектировано. Не полный GUI E2E. Внешние вызовы запрещены Python firewall/audit-hook в GUI probe.
- Список 52 фактически установленных пакетов из лога закреплён в requirements-windows-gui.txt. Это набор для проверенного startup, не доказанный полный runtime lock.

## Локальный Linux batch4
73 passed in 1.83s, 18 файлов / 71 уникальная AST-декларация; 2 параметризованных теста по 2 случая. CPython 3.13.5, pytest 9.0.2; disposable checkout, изолированные HOME и data; Python audit-hook запрещает сетевые вызовы и запуск внешних процессов. Команда повторения: `python tools/migration/audit_baseline.py --out baseline-evidence --run-reviewed --batch batch4`. Использовался такой же pytest guard и список BATCH4, новая CI обвязка ещё не проверена. Запуски 68 + 67 + 73 = 208 локальных PASS; 5 отдельных Windows Qt PASS. Числа не являются полным прогоном.

| Файл | Декларации |
|---|---:|
| test_account_catalog_auto_archive.py | 5 |
| test_account_full_sync_persistence.py | 1 |
| test_incremental_qc_fingerprint.py | 2 |
| test_qc_persistence_batching.py | 3 |
| test_publisher_boundary.py | 5 |
| test_reimport_qc_unified.py | 2 |
| test_source_http_transport.py | 4 |
| test_source_http_first_chunking.py | 2 |
| test_rulate_editor_layout_recovery.py | 12 |
| test_rulate_statistics.py | 5 |
| test_translation_editor_replace.py | 4 |
| test_translation_editor_russian_titles.py | 7 |
| test_translation_editor_chapter_reorder.py | 4 |
| test_translation_failed_retry.py | 4 |
| test_statistics_chart_utils.py | 2 |
| test_statistics_charts_and_ads.py | 3 |
| test_boosty_queue_repository.py | 2 |
| test_runtime_worker_lifecycle_regressions.py | 4 |

Реестр: 46 записей S2, 204 сопоставленные декларации, 1217 несопоставленные; 0 принятых Rust-функций. Новый static triage создаёт очередь по файлам для всех деклараций, не автоматически сопоставляет пользовательские функции и не разрешает запуск неизвестных тестов.
