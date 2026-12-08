# M01/M02 — пятый пакет (2026-12-08)

Эталон: `1d137e2da8e8ede685e4194e6a45670ecd29a3a5`. Перед локальным запуском проверено 828 файлов побайтно против оригинального ZIP SHA-256 5fe66f6431d9c321590cecf4203f0009caed8f50a57f8cb4cf1d7ce7517df5fa.

## Подтверждённый CI
[48046733868](https://github.com/Lalalalendia/fuul/actions/runs/48046733868): Linux 68+67+73 = 208 PASS; Windows 67+67+73 = 207 PASS, 1 FAIL (исходный restore test WinError 5, #4). Все шесть jobs завершили проверку registry и статическую triage 260 файлов, 1421 AST-деклараций; тогда 204 mapped. [Повторный pinned GUI](https://github.com/Lalalalendia/fuul/actions/runs/48046574458): SUCCESS, pip check PASS, 5 Rulate pacing PASS. Скриншот не инспектирован. Это не полный набор тестов.

## Локальный batch5
42 passed in 1.04s; 8 файлов, 42 отдельные декларации. Linux Python 3.13.5 pytest 9.0.2; очищенное окружение, временный HOME/FULL_CYCLE_DATA_DIR/basetemp, PYTHONPATH=src:tests, PYTEST_DISABLE_PLUGIN_AUTOLOAD=1, PYTHONDONTWRITEBYTECODE=1, PYTHONUTF8=1. Python audit-hook блокирует socket.connect/getaddrinfo/gethostbyname/sendto и subprocess.Popen/os.system/os.startfile/os.posix_spawn/os.exec; это не нативный network sandbox. Команда повторения после установки requirements-reviewed.txt: `python tools/migration/audit_baseline.py --out baseline-evidence --run-reviewed --batch batch5`. Новый CI ещё не выполнен на момент записи.

| Файл | PASS |
|---|---:|
| test_translation_response_identity_normalization.py | 9 |
| test_translation_text_salvage.py | 7 |
| test_translation_storage.py | 6 |
| test_glossary_matcher_hot_path.py | 5 |
| test_source_toc_duplicate_titles.py | 4 |
| test_source_request.py | 5 |
| test_rulate_project_resolver.py | 2 |
| test_translation_cost_authority.py | 4 |

250 локальных PASS суммарно по четырём раздельным прогонам (68+67+73+42); 54 функциональных записи S2, 246 сопоставленных деклараций из 1421, 1175 не сопоставлены. 5 отдельных Windows Qt PASS. Rust lab принят только в указанной области; ни одна production Rust-функция не принята.
