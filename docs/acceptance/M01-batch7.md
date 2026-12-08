# M01/M02 — седьмой пакет: Boosty и оркестрация источников

2026-12-08. Python `1d137e2da8e8ede685e4194e6a45670ecd29a3a5`. Свежая распаковка 828 исходных файлов ZIP SHA-256 5fe66f6431d9c321590cecf4203f0009caed8f50a57f8cb4cf1d7ce7517df5fa. CPython 3.13.5 Linux, отдельные HOME, FULL_CYCLE_DATA_DIR, PYTHONPATH=src:tests, PYTEST_DISABLE_PLUGIN_AUTOLOAD=1, PYTHONDONTWRITEBYTECODE=1, PYTHONUTF8=1, временный pytest basetemp. Python audit hook блокирует socket.connect/getaddrinfo/gethostbyname/sendto и subprocess.Popen/os.system/os.startfile/os.posix_spawn/os.exec; это не нативный sandbox. Фактический результат: **67 passed in 1.71s**, 14 файлов / 65 AST declarations (один параметризованный тест даёт 3 случая).

| Модуль | Cases PASS |
|---|---:|
| test_boosty_chapter_counts.py | 2 |
| test_boosty_file_books.py | 6 |
| test_boosty_manager.py | 15 |
| test_boosty_optional_tag.py | 8 |
| test_boosty_planning.py | 3 |
| test_boosty_repository.py | 1 |
| test_boosty_run_journal_v3.py | 2 |
| test_boosty_shared_rulate_accounts.py | 2 |
| test_boosty_single_post_controller_v3.py | 3 |
| test_boosty_txt_export.py | 10 |
| test_source_catalog_invariants.py | 10 |
| test_source_chunk_soft_errors.py | 1 |
| test_source_http_first_catalog.py | 2 |
| test_source_parser_structure.py | 2 |
| Total | 67 |

Воспроизводимый запуск: `python tools/migration/audit_baseline.py --out baseline-evidence --run-reviewed --batch batch7` после установки requirements-reviewed.txt. CI этого пакета ещё не подтверждён. Browser tests test_boosty_editor_paragraphs_v3.py и test_boosty_tag_no_scroll.py требуют реального Chromium и не включены в этот пакет; отдельно подготовить offline browser acceptance. Не было реальных публикаций, авторизации, платных API или сетевых запросов. SOURCE-031 — инфраструктурный контракт, не отдельная пользовательская функция и не предписание повторить пути Python.

Сумма локальных успешных случаев по шести независимым прогонам: 422 (355+67); 87 записей S2, 416 сопоставленных деклараций из 1421, 1005 остаются. Это не полный прогон или процент Rust-эквивалентности. Пять Rulate Qt cases ранее отдельно PASS на Windows. Известный Windows restore FAIL #4 остаётся.