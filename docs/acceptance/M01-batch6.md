# M01/M02 — шестой пакет: парсеры источников (2026-12-08)

Эталон: `1d137e2da8e8ede685e4194e6a45670ecd29a3a5`. Локально выполнено на чистой распаковке 828 файлов исходного ZIP, без изменения исходников.

## Подтверждённый CI
[48048346211](https://github.com/Lalalalendia/fuul/actions/runs/48048346211): Linux 68+67+73+42=250 PASS; Windows 67+67+73+42=249 PASS, 1 известный FAIL `test_streamed_hashes_zip_and_restore_preserve_wal_commits` (WinError 5, #4). Все остальные задания SUCCESS. Новый Rust lab [48048346303](https://github.com/Lalalalendia/fuul/actions/runs/48048346303): 4/4 SUCCESS. Повторный зафиксированный Qt startup был принят ранее; настоящие пользовательские сценарии ещё не пройдены.

## Локальный batch6
105 passed in 1.43s; 15 файлов, 105 AST-деклараций. CPython 3.13.5, pytest 9.0.2, Linux; чистая распаковка, временный HOME/FULL_CYCLE_DATA_DIR, PYTHONPATH=src:tests, PYTEST_DISABLE_PLUGIN_AUTOLOAD=1, PYTHONDONTWRITEBYTECODE=1, PYTHONUTF8=1. Python audit-hook блокировал socket.connect/getaddrinfo/gethostbyname/sendto и subprocess.Popen/os.system/os.startfile/os.posix_spawn/os.exec. Не является нативной сетевой песочницей. Реальные сайты, авторизация, публикация, CAPTCHA и платные API не использовались.

| Файл | PASS |
|---|---:|
| test_101kanshu_source_parser.py | 5 |
| test_101kks_source_cleanup.py | 8 |
| test_ffxs8_source_profile.py | 12 |
| test_fictionzone_source_profile.py | 8 |
| test_greatlyname_source_profile.py | 4 |
| test_ixdzs8_source_parser.py | 7 |
| test_ixdzs_tw_source_parser.py | 8 |
| test_nana00_source_parser.py | 6 |
| test_qidiy_source_parser.py | 5 |
| test_ttks_site_profile.py | 12 |
| test_twbook_site_profile.py | 5 |
| test_twkan_source_parser.py | 6 |
| test_xqishuta_source_parser.py | 7 |
| test_timotxt_source_normalization.py | 9 |
| test_source_common_reader_cleanup.py | 3 |

Команда нового воспроизводимого CI: `python tools/migration/audit_baseline.py --out baseline-evidence --run-reviewed --batch batch6` после установки requirements-reviewed.txt. CI этой партии пока NOT RUN; локальный JUnit создан отдельно.

355 локальных PASS суммарно по 5 независимым прогонам (68+67+73+42+105); 69 записей S2, 351 сопоставленная декларация, 1070 несопоставленных. Это инвентаризация тестов, не процент функционального паритета. Полные исходные tests и production Rust ещё не приняты. Триггер Python CI уточнён: изменение только лабораторных Rust-файлов больше не повторяет всю Python-матрицу; изменения скриптов аудита, реестра, requirements, baseline продолжают запускать её.
