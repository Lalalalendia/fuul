# M01/M02 — восьмой пакет: перевод, глоссарий и обмен главами

2026-12-08. Python `1d137e2da8e8ede685e4194e6a45670ecd29a3a5`. Свежая распаковка 828 исходных файлов ZIP SHA-256 5fe66f6431d9c321590cecf4203f0009caed8f50a57f8cb4cf1d7ce7517df5fa. CPython 3.13.5 Linux, отдельные HOME, FULL_CYCLE_DATA_DIR, PYTHONPATH=src:tests, PYTEST_DISABLE_PLUGIN_AUTOLOAD=1, PYTHONDONTWRITEBYTECODE=1, PYTHONUTF8=1, временный pytest basetemp. Audit hook блокирует Python socket/process calls; не native sandbox. Фактический результат: **120 passed, 1 skipped in 1.77s**, 16 файлов /121 AST declaration.

| Модуль | PASS | SKIP |
|---|---:|---:|
| test_special_chapter_titles.py | 7 | 0 |
| test_publish_picker_russian_title_status.py | 4 | 0 |
| test_chapter_exchange.py | 11 | 0 |
| test_translation_compact_atom_protocol.py | 6 | 0 |
| test_translation_contamination_guards.py | 9 | 0 |
| test_translation_debt_scope_isolation.py | 8 | 0 |
| test_translation_pack_scope_isolation.py | 7 | 0 |
| test_translation_recovery_false_positive_regression.py | 15 | 0 |
| test_translation_r1516_cleanup.py | 6 | 0 |
| test_translation_r1517_source_reflow.py | 5 | 0 |
| test_translation_r1519_publication_boundary.py | 5 | 0 |
| test_glossary_multi_evidence.py | 2 | 0 |
| test_glossary_runtime_quality_contracts.py | 25 | 1 |
| test_glossary_generation_contract.py | 5 | 0 |
| test_translation_epub_bridge.py | 3 | 0 |
| test_translation_packing_telemetry.py | 2 | 0 |
| Всего | 120 | 1 |

Пропуск: `tests/test_glossary_runtime_quality_contracts.py::test_effective_glossary_preserves_scope_authority_and_available_provenance`, причина PyQt6 отсутствует. Не считать PASS; CI reviewed (без Qt) разрешает исключительно этот конкретный skip с исходной причиной, иначе job FAIL. Повтор с полной Qt-средой требуется отдельно. Воспроизведение: `python tools/migration/audit_baseline.py --out baseline-evidence --run-reviewed --batch batch8`. На момент записи новый CI не подтверждён.

Предыдущий [CI 48051851042](https://github.com/Lalalalendia/fuul/actions/runs/48051851042): Linux 422 PASS; Windows 421 PASS и один прежний restore FAIL #4; batch7 67 PASS на обеих ОС. [Rust CI 48051851085](https://github.com/Lalalalendia/fuul/actions/runs/48051851085) 2/2 SUCCESS. Суммарно 542 локальных PASS по семи раздельным прогонам, одна новая декларация BLOCKED; 103 записи S2, 537 сопоставленных деклараций из 1421, 884 остаются. Не процент функционального паритета. Исходники и тесты не изменены.

## CI follow-up
[Linux CI 48053138637/job/147431706306](https://github.com/Lalalalendia/fuul/actions/runs/48053138637/job/147431706306): 120 PASS, 1 exact Qt SKIP, registry 537 mappings. [Windows](https://github.com/Lalalalendia/fuul/actions/runs/48053138637/job/147431706455): runner crashed at print(result.stdout, result.stderr) with cp1252 UnicodeEncodeError after pytest subprocess; JUnit not inspected here, no pass/fail count inferred. Outer audit runner now explicitly configures UTF-8, leaving original tests unchanged and preserving test exit status. Re-run pending. Existing separate SQLite restore FAIL remains.
## Windows after UTF-8 fix
[48053750293/job/147433808778](https://github.com/Lalalalendia/fuul/actions/runs/48053750293/job/147433808778): 116 passed, 4 failed, 1 skipped. All four failed before translation logic at asyncio.run -> ProactorEventLoop -> socket.socketpair -> CPython socket._fallback_socketpair -> connect to 127.0.0.1. Narrow test guard exception recognizes only that exact stdlib code object and numeric loopback destination on Windows; direct loopback and external connects, DNS, subprocesses remain denied. Guard self-test includes real asyncio loop startup and synthetic denied audit events. No original tests changed. Re-run pending. Qt workflow additionally runs the single missing glossary provenance test under pinned PyQt6; result pending.

## Follow-up после исправления изоляции
[48055114209/job/147438539676](https://github.com/Lalalalendia/fuul/actions/runs/48055114209/job/147438539676): Windows batch8 120 PASS, 1 SKIP; asyncio guard self-test PASS, previous four harness-blocked tests passed. 13/14 Python jobs SUCCESS; all reviewed Linux 542 PASS + 1 SKIP, Windows 541 PASS + 1 original restore FAIL + 1 SKIP. Separate [Qt CI 48055115559](https://github.com/Lalalalendia/fuul/actions/runs/48055115559/job/147438545807): 5 Rulate PASS, glossary test executed but FAIL AttributeError (fake SimpleNamespace lacks build_timotxt_normalization_mapping, settings_store/projects.py:190). It is not proof of failure of actual SettingsManager. Preserve both original FAIL and prior SKIP; add separate full characterization. BASE-GLOSSARY-001.
