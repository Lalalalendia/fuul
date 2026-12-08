# M01/M02 — третий пакет, 2026-12-08

Python baseline: `1d137e2da8e8ede685e4194e6a45670ecd29a3a5`. 67 passed, 1 collection skipped in 1.22s (Linux CPython 3.13.5, pytest 9.0.2). Изолированные HOME, FULL_CYCLE_DATA_DIR, PYTHONPATH=src:tests, PYTEST_DISABLE_PLUGIN_AUTOLOAD=1, PYTHONUTF8=1, временный pytest basetemp. 12 исполненных файлов; test_rulate_paced_request_paths.py пропущен на importorskip("PyQt6.QtCore"), его 5 деклараций не выполнены. Итого 135 PASS в двух независимых расширенных локальных прогонах (68 + 67), не единый полный прогон.

| Файл | PASS |
|---|---:|
| test_runtime_data_location.py | 13 |
| test_activity_registry.py | 2 |
| test_automation_run_persistence.py | 5 |
| test_api_key_bulk_parser.py | 11 |
| test_api_key_storage_validation.py | 4 |
| test_legacy_gemini_key_import.py | 4 |
| test_source_identity_dedup.py | 5 |
| test_source_chapter_title_dedup.py | 3 |
| test_source_chapter_storage.py | 4 |
| test_publish_continuity_warning.py | 5 |
| test_rulate_rate_control.py | 9 |
| test_source_missing_page_detection.py | 2 |

CI [48041790818](https://github.com/Lalalalendia/fuul/actions/runs/48041790818): FAIL на обеих ОС при collection — отсутствовал requests. Linux restore probe подтвердил прежний неатомарный сценарий; Windows probe не наблюдал искусственно внесённый отказ. Возможная причина: сравнение неканонических Windows temp paths; исправлен только диагностический скрипт (resolve обеих сторон), результат ещё не подтверждён. Исходный WinError 5 из #4 не закрыт.

Действия: закреплены наблюдавшиеся версии requests и транзитивных зависимостей; матрица двух независимых наборов (68/67) на двух ОС; запускается отдельное исследование среды реального Qt с пустым data, записью pip freeze и снимком окна, firewall запретом исходящего трафика для Python и audit-hook запретом внешних процессов/сетевых вызовов в GUI probe. Кандидат runtime requirements не является исходным lock. Не утверждаем полную сетевую изоляцию всех дочерних процессов/нативных библиотек или полный GUI E2E; внешние операции в данном сценарии не инициируются. CI результаты новой версии ещё не получены.

Реестр: 28 функциональных записей S2; 133 сопоставленные AST-декларации (61 прежняя + 67 PASS + 5 BLOCKED); 1288 ещё не сопоставлены. Rust-паритет NOT RUN. Исходные тесты и приложение не менялись.
