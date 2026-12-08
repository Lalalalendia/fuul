# M01 — первичный аудит исходной версии (частичная приёмка)

Эталон: `1d137e2da8e8ede685e4194e6a45670ecd29a3a5`. Архив SHA-256: 5fe66f6431d9c321590cecf4203f0009caed8f50a57f8cb4cf1d7ce7517df5fa.
Локальная среда: Linux x86_64 (kernel 6.18.64, glibc 2.41), CPython 3.13.5, SQLite 3.46.1, pytest 9.0.2. PyQt6 отсутствует. Изоляция: чистая распаковка архива, временные HOME, FULL_CYCLE_DATA_DIR и pytest basetemp, очищенное окружение, отключена автозагрузка pytest plugins. Проверенные тесты локальны, без реальных API/публикаций; аппаратной сетевой песочницы не утверждаем.

## Статический аудит
828 файлов (8 985 394 байта); 814 Python-файлов; 260 файлов test_*.py и вспомогательный tests/source_contracts.py; 1 421 объявление test_* в AST tests/, не число собранных pytest cases. Все Python-файлы разобраны без SyntaxError. 23 каталога первого уровня внутри src/full_cycle_app плюс два корневых Python-файла. Полный каталог путей, хешей и объявлений генерирует tools/migration/audit_baseline.py.

## Исполненные тесты (локально)
| Файл | PASS |
|---|---:|
| test_startup_backup_guard.py | 9 |
| test_adaptive_key_spend.py | 6 |
| test_backup_optimized.py | 2 |
| test_db_backup_retention.py | 2 |
| test_backup_idle_policy.py | 2 |
| test_ui_backup_nonblocking_contract.py | 4 |
| Всего | 25 |

Фактический результат: 25 passed in 0.62s. Часть тестов проверяет текст/AST, часть использует Qt stubs; реальные SQLite/WAL/ZIP и чистые алгоритмы исполняются. Не выдавать за GUI/live/parity. На GitHub повтор ещё не подтверждён.

Команда фактического локального прогона (из чистой распаковки):
```bash
tmp=$(mktemp -d)
env -i PATH="$PATH" HOME="$tmp" PYTHONPATH="$PWD/src:$PWD/tests" FULL_CYCLE_DATA_DIR="$tmp/data" PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONDONTWRITEBYTECODE=1 python -m pytest -q -p no:cacheprovider --basetemp "$tmp/pytest" tests/test_startup_backup_guard.py tests/test_adaptive_key_spend.py tests/test_backup_optimized.py tests/test_db_backup_retention.py tests/test_backup_idle_policy.py tests/test_ui_backup_nonblocking_contract.py
```

Команда нового воспроизводимого стенда (повтор предстоит CI):
```bash
python -m pip install -r tools/migration/requirements-reviewed.txt
python tools/migration/audit_baseline.py --out baseline-evidence --run-reviewed
```

## Архитектурный checker (исходный FAIL)
Команда: `python scripts/check_architecture.py`. Exit 1; 19 сообщений:
- 12 global monkey patch в translation/gemini/os_patch.py: builtins.open, os.exists, os.listdir, os.makedirs, os.remove, os.rename, os.replace, os.isdir, os.isfile, zipfile.ZipFile.__init__, QtWidgets.QMessageBox.critical, sqlite3.connect.
- 7 transitional files: translation/controller_shared.py, projects/ui/card/shared.py, ui/main_window/shared.py, translation/gemini/os_patch.py, translation/ui/editor/shared.py, statistics/ui/dashboard/shared.py, statistics/ui/windows/shared.py.

Эти находки — исходный baseline. Не исправлять без изучения причины. Полный запуск Python, полный lock зависимостей, сбор тестов и настоящий GUI — NOT RUN/BLOCKED (PyQt6 отсутствует в локальной среде).
