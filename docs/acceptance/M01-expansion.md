# M01/M02 — расширение проверяемого эталона, 2026-12-08

Python SHA: `1d137e2da8e8ede685e4194e6a45670ecd29a3a5`. Исходные файлы и тесты не изменены.

## CI исходных 25 случаев

- [48040584864](https://github.com/Lalalalendia/fuul/actions/runs/48040584864): Ubuntu SUCCESS; Windows FAIL до запуска pytest: byte mismatch scripts/check_architecture.py из-за преобразования окончаний строк. Исправление .gitattributes в 128c71a.
- [48040701522, Ubuntu](https://github.com/Lalalalendia/fuul/actions/runs/48040701522/job/147388944587): SUCCESS (25/25).
- [48040701522, Windows](https://github.com/Lalalalendia/fuul/actions/runs/48040701522/job/147388943850): 24 PASS, 1 FAIL (3.48 s). Контроль байтов теперь пройден. `test_backup_optimized.py::test_streamed_hashes_zip_and_restore_preserve_wal_commits` → `PermissionError [WinError 5]` при `os.replace(temp_target, target)`, backup.py:412. После UPDATE контекст sqlite3.Connection не закрывает соединение. Это гипотеза о причине тестового сбоя, не подтверждение дефекта реального startup. [#4](https://github.com/Lalalalendia/fuul/issues/4).

## Локальный прогон расширенного набора

Linux; CPython 3.13.5; SQLite 3.46.1; pytest 9.0.2; RapidFuzz 3.14.3; bs4 4.14.3; lxml 6.1.1; PyQt6 отсутствует. Очищенное окружение, временный HOME/FULL_CYCLE_DATA_DIR, PYTHONPATH=src:tests, PYTEST_DISABLE_PLUGIN_AUTOLOAD=1, без реальных публикаций/API. Повторный запуск с PYTHONUTF8=1: **68 passed in 1.27s** (первый совместный прогон 1.32s). JUnit содержит 68 случаев; 61 уникальная AST-декларация: 25 прежних + 36 новых, одна из новых имеет 8 параметров.

| Добавленный файл | Случаи PASS |
|---|---:|
| test_boosty_publication_sequence_v4.py | 12 |
| test_boosty_title_limit_v5.py | 9 |
| test_boosty_worker_safety_v3.py | 3 |
| test_account_switch_nonblocking.py | 4 |
| test_alignment_term_qc_priority.py | 2 |
| test_project_translation_prompt.py | 1 |
| test_source_chapter_order_guard.py | 6 |
| test_source_domain_circuit_breaker.py | 6 |
| Всего новых | 43 |
| Совместно с исходным набором | 68 |

Команда повторного прогона и новый диагностический стенд: `python tools/migration/audit_baseline.py --out baseline-evidence --run-reviewed` после установки `tools/migration/requirements-reviewed.txt`. Состав allowlist — REVIEWED в скрипте. Расширенный CI на момент записи ещё не проверен. Не менять исходные тесты, не скрывать Windows FAIL. Настоящий Qt, DOM, платные API и реальные публикации не испытаны.

## Отдельная диагностика восстановления

`PYTHONPATH=src python tools/migration/probe_restore.py` на Linux, только временные синтетические SQLite:
- Явно закрытые соединения: PASS, восстановлен projects.sqlite3, emergency snapshot создан, pending marker удалён.
- Удерживаемое соединение Windows: NOT_APPLICABLE в Linux; ожидает Windows.
- Инъекция PermissionError при замене второй из двух БД: первая вернулась в original, вторая осталась changed, marker сохранён, повтор после снятия инъекции PASS. Наблюдаемое смешанное поколение подтверждает неатомарность набора БД; это риск, а не желаемый будущий контракт. Не доказан реальный производственный инцидент. [#4](https://github.com/Lalalalendia/fuul/issues/4).

## Реестры и контроль
15 функциональных записей S2, 61 сопоставленная декларация, из 1421 декларации остаются 1360 несопоставленными. Знаменатель пользовательских функций не утверждён. Проверка ссылок check_registry.py генерирует полный ledger, но не заменяет ручную семантическую классификацию. Rust parity — NOT RUN.
