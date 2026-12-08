# M06 — безопасная совместимость существующих данных (candidate)

Эталон Python `1d137e2da8e8ede685e4194e6a45670ecd29a3a5`. PR #6 merged. Read-only scope accepted on both OS; M06 not complete.

Rust начинает с read-only SQLite, а не с новой схемы. `fuul-storage-core` использует rusqlite 0.32.1 bundled, sha2 0.10.8, serde_json 1.0.140 (прямые версии закреплены, Cargo.lock разрешён в Linux CI и закоммичен; прежние registry package checksums неизменны). Открытие без CREATE/WRITE; query_only. Проверяются точные schema_version и SHA-256 DDL по формату Python StartupBackupGuard, все четыре основные базы, совместимость обычных JSON-маркеров Python, причины необходимости backup. Build identity передаётся явно; Rust не записывает Python marker. Неканонические типы в core_schema могут консервативно требовать backup. Отсутствие файла не создаёт БД. Повреждённая БД — ошибка, а не пустой результат.

Реальные строки source_chapters читаются из базы, созданной оригинальным ProjectStore; все колонки и NULL сохраняются, сортировка chapter_index, фильтр source ID. Неизвестные BLOB/невалидный UTF-8/непредставимые числа не маскируются. Проверяются две независимые source identities, машинный перевод, ручная редакция, пустой результат, Unicode, DML против DDL, committed WAL и ошибки. Сравнение хешей существующих DB/WAL/marker контролирует неизменность содержимого; SQLite read-only WAL может работать с координационными sidecar, это не обещание неизменности всего каталога.

## Дальнейшие ворота M06
1. DONE (read-only scope): одинаковый lock и PASS discovery + locked CI на Windows/Linux.
2. Зафиксировать реальные схемы и compatibility operations, типы, constraints, индексы, историю старых версий (если доступны реальные обезличенные fixtures); не переписывать схему ради эстетики.
3. Подтвердить чтение проектов, глав, glossary, queue и связанных данных с Python-generated DB fixtures, точные границы выбора и изменения оригинала/редакции.
4. До любой записи обеспечить резервный снимок, проверку целостности и контролируемое восстановление. Миграции только на копии, сравнение до/после и обратная совместимость по утверждённому контракту.
5. Разобрать #4: закрытие всех соединений до restore и восстановление нескольких БД при отказе. Не копировать неатомарность как обязательное поведение; согласовать защитные гарантии.
6. Затем writer serialization, bounded readers, WAL и crash/restart tests; real storage lifecycle integration.

Никакие данные реального пользователя не использованы. Чтение отдельной таблицы и schema guard не означают принятый M06 или возможность безопасной замены Python.

## Linux discovery evidence
[CI 48055710185/job/147440550775](https://github.com/Lalalalendia/fuul/actions/runs/48055710185/job/147440550775), candidate e7d04108238437583f1d2419e400a83fca171b24: 17 read-only SQLite scenarios PASS, 3 storage unit tests PASS, existing 17 source-core unit tests PASS. Python SQLite 3.45.1. Candidate SHA256 b73abf8bbda43e71a2ec0335757f5ae3c781c7fc4fead895c380269dab0020d5. Cargo.lock 57 package entries including workspace; all previously locked registry package version/checksum tuples retained. Windows discovery was not completed at the time of this record; regular locked CI now includes storage scenario. No write-path acceptance.

[Read-only locked acceptance](../acceptance/M06-readonly.md). Further stages remain open.

## M06 snapshot staging candidate (STORAGE-002)
Preserve Python fixed six owned database paths plus gemini/projects/project_*/translation_quality.sqlite; exclude browser and transient queues. Resolve paths under data root, reject external aliases; fresh isolated output directory outside source root, no overwrite or live writes. SQLite Backup API 2048-page batches and 20ms retry, committed WAL visible, no uncommitted transaction, quick_check, standalone journal mode, close handles and sync each file, SHA256 and size. Private staging only; cleanup ordinary failures, no crash-journal or publication contract yet. Explicit bounded step budget (30s per DB, not hard wall-clock timeout; SQLite calls may take time) is a conservative candidate change from unbounded Python retries, not a measured improvement. Multi-DB snapshots remain sequential (not a single global transaction). Existing Python archive format is tested by comparing all eight logical snapshots with original manager ZIP and verifying a test-only Python ZIP made from Rust payloads. Native Rust ZIP writer, streamed hash while packing, compression policy, retention, skip signature, scheduled restore and all-or-nothing multi-DB recovery remain unimplemented. Tests only synthetic data. PR #7 merged; 13 checks PASS on each OS. [Evidence](../acceptance/M06-snapshot.md).
