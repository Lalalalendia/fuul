# FUUL — интеграционный пакет R1 и путь до релиза

Дата: 2026-12-13. Основание main: `139cc8bddb2b026ee24665eb2d7f9890101e1bb9`.

## Объединение

Новый draft PR направлен непосредственно в main. Два родителя интеграционного коммита: Qt/M10 `80e315777c1fdfc29e7961f3b76716a41663488c` (#131) и opt-in browser `5e3e7bb544b99f54e95f970d6bc1178129f4d1cc` (#125). Все 14 предыдущих PR (#115, #116, #117, #119, #120, #121, #122, #123, #124, #126, #127, #128, #129, #130) являются предками Qt/M10; их SHA проверены сравнением Git. Вместе с #125 и #131 это 16 исходных открытых PR. #66 (устаревшая отдельная ветка support floor) не входит в пакет и требует самостоятельного решения. Никакой PR не закрыт, main не изменён.

Сравнение полных Git-деревьев относительно одного main: Qt/M10 175 путей, browser 56 путей, один общий путь, объединение 230 путей до обновления документации. Все непересекающиеся blob/mode перенесены без изменения. Единственное пересечение — chapter_ops.rs: сохранить общий очиститель source-core и append_missing_source_chapters из браузерного кандидата; перенести вызов save_edit_in и общий helper Qt для безопасного ручного редактирования перевода. Существующий API замены глав не отменяется, append-only не перезаписывает существующие строки. Без новых библиотек, изменений Python-эталона или ослабления ограничений архитектуры.

## Подтверждённые результаты родителей

| PR | Проверки |
|---|---|
| #121 | 7/8 workflow SUCCESS, исходный Python baseline FAIL |
| #130 | 7/8 workflow SUCCESS, исходный Python baseline FAIL |
| #125 | 4/4 SUCCESS (opt-in browser, local fixtures, portable pilot) |
| #129 | 5/5 SUCCESS |
| #131, 80e31577 | Repository rules, signed updater transaction (включая writable twin Windows/Linux), M06 backup policy, M10 native Qt SUCCESS; core, native desktop и combined candidate выполнялись при проверке |

Ни один результат родителя не является доказательством приёмки интеграционного SHA. Нужен свежий полный CI по main-based diff, включая browser-spike и native desktop; фиксировать все выводы без переноса статусов.

## Блокер исходного Python

#4 / #118, [Windows baseline log](https://github.com/Lalalalendia/fuul/actions/runs/48993357530): initial job 67 passed / 1 failed, test_backup_optimized.py::test_streamed_hashes_zip_and_restore_preserve_wal_commits, WinError 5 при замене projects.sqlite3. Диагностическая A/B копия с детерминированным close прошла ранее в #118; исходная ошибка не скрыта. Не менять frozen Python или переводить FAIL в SUCCESS без решения владельца. Отдельно проверять production multi-DB recovery.

## Пять пакетов

| ID | Приоритет | Результат / критерий |
|---|---|---|
| R1 | P0 | Общий main-based кандидат, свежее CI и сверка исходного функционала; только после принятого решения по исходной ошибке/политике слияния объединять и закрывать поглощённые PR |
| R2 | P0 | Qt: доступные настоящие окна, settings, аккаунты/проекты, рабочие редактирования и полный owner lifecycle задач; с реальными схемами и disposable writable profile, проверяемым backup/restore; сохранить исходное поведение |
| R3 | P0 | Сбор/перевод/глоссарий/публикация: связать готовое Rust-ядро с GUI и storage, end-to-end на фикстурах; разрешённая operator acceptance Шуба/101/Rulate/Boosty, без обхода защит и без несанкционированной публикации. Playwright opt-in, ChromeDriver retained до отдельной cutover acceptance |
| R4 | P0 | Production updater: закрыть PROD-01–07 из M10K-production-readiness.md, использовать уже проверенные подписи, backup, journal, rollback и packager; не активировать ключ/канал до принятого installed lifecycle |
| R5 | P0 | Установить функциональный знаменатель, закрыть критические gaps по исходным сценариям, fresh Windows/Linux clean-machine, аварийные, нагрузочные проверки; review лицензий/комплектации, ключ/подписанный immutable release только с согласием владельца |

R2–R4 параллельно при соблюдении ownership и после общего baseline; отдельные интеграционные ветки с конечными вертикальными результатами. R5 после их приёмки. Реальные credentials, платные запросы и публикации только в отдельно согласованных испытаниях. Это не финальный релиз и не обещание полного паритета.

## R3b — DB→EPUB→перевод→DB (кандидат)

R2a #133 e4b41236 6/6 SUCCESS. R3a #134 1d54b3ef 5/7 SUCCESS на момент начала, R4a #136 96aaeefc architecture SUCCESS, прочие проверки выполнялись. R3b отдельный пакет от R1. Сохранить исходный Python translator EPUB bridge: manual source edit > normalized source > raw source, точный SHA-256 исходного текста, byte-exact XHTML и стабильный chapter path. Новый DatabaseChapterJob принимает выбранные account/project/source/chapter только через существующий disposable FixtureWriteSession (lease + verified startup backup), создаёт отдельный новый workspace, EPUB и owned Queue. primary_input/queue подключают уже реализованный primary translator, не raw-text и не новый провайдер. Импорт только после COMPLETED, deterministic_accepted, завершённой очереди, проверенной карты, точного локального XHTML, quality revision и provenance; сохраняется очередь; SQL использует общий canonical prepared translation write. Сравнение обеих ревизий в immediate transaction, запрет замены существующего/ручного/опубликованного перевода. Источник и publish state не меняются. Тесты Python schema + actual Rust recorded provider primary path, Python mapping parity, wrong account, manual protection, неправильная карта, повторный импорт и изменение source между provider и DB commit. Никаких реальных API-вызовов. Это single-chapter integration contract, не полный GUI job runtime, не доказательство семантического QA, полного batch/debt/recovery или production authority. Новый CI pending.

R3b correction: quality revisions in the job-local workspace are not globally meaningful. After the source/target compare, import the accepted XHTML revision and complete alignment into the original `data/gemini/projects/project_<id>/translation_quality.sqlite` layout under the fixture root; persist the returned canonical revision ID (not the job-local ID). Reject foreign paths; stale chapter import does not register a project-level revision. Queue/map/output remain in the private job workspace; no claim that the original project's complete translation_map/recovery session has been migrated. The quality DB and projects DB are separate durable resources, so a failed final chapter commit may retain an unreferenced immutable revision. CI checks the canonical reference and alignment. Production still HOLD.

R3b correction (5e14ac05 CI): the frozen Python source snapshot explicitly uses soup.body or soup; Rust canonical source IDs follow that exact contract. The original standalone provider bundle marks the full document, including head/title, so full legacy XHTML yielded four provider domains versus three canonical body units and was correctly rejected by Owned::prepare before provider admission. Keep the standalone full-document API unchanged; use the canonical body scope consistently in owned chapter prepare/resume/finalize. Do not relax exact 1:1 source identity. A simple head/title that exactly duplicates the original body heading is mirrored from its accepted translated heading (escaped as text); unrelated/ambiguous metadata is retained, not assigned a false source-unit identity. Add direct full-XHTML mapping and metadata mirror tests, rerun complete original-schema DB bridge. This is a deliberate correction to the owned execution boundary, not a claim that all legacy recovery checkpoints or distinct metadata title translation are compatible. Fresh CI pending.

R3b compatibility correction after f018ff40: original full-document offline chapter pipeline and legacy checkpoint coverage must retain exact Python parity. Introduce explicit canonical_body_v1 source_scope only in owned native primary preparation and its persisted recovery checkpoint. Legacy prepare/finish/finish_planned stay full-document; deferred recovery reads the stored scope and rejects unknown values rather than guessing or changing atom identities. Duplicate metadata-title mirroring only applies to the explicitly body-scoped path. New regression test proves legacy four vs owned three domains and rejects unknown scope. Original Python comparison fixtures untouched. Prior SQLite roundtrip passed, but complete frozen parity and Windows browser acceptance still require fresh CI. The previous Windows browser failure was an unconfirmed worker receipt, not established to be a translation defect.
