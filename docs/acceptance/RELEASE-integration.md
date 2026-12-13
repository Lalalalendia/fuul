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

## R2a — локальное управление карточкой (кандидат)

На R1 e1dcf9ff 10/13 workflow SUCCESS, M08 native desktop и M10J1 combined ещё выполнялись, frozen Python baseline FAIL. В отдельной дочерней ветке подключить три исходных действия Qt: состояние проекта (active/completed/archive), явные N:M связи сохранённых source-глав с выбранными Rulate-главами, удаление связей выбранных Rulate-глав только текущего источника. Существующий persistent fixture writer с проверенной startup backup и эксклюзивным lease — единственный путь записи; query-only/installed health режимы остаются закрыты для записи. Immediate transactions, account/project/source scope, optimistic lifecycle check, actual stored chapter identity checks, bounded selections/pairs, no remote mutation. Состояние pipeline, тексты и publication metadata не меняются. Родительская таблица и обе вкладки карточки перечитываются, нет оптимистической фиктивной успешности. QPointer guards закрытую карточку, один write callback на сессию. Сравнение фактических GUI действий с оригинальными Python методами на startup backup; отдельные негативные проверки stale lifecycle, чужих scope, несуществующих local/remote IDs и read-only. Native TOC пока содержит только сохранённые строки (не весь внешний каталог). Настройка auto_check намеренно не активирована, пока отсутствует рабочий scheduler; перевод, сеть, публикация и production writes не включены. Новые проверки ожидают CI.

## R3a — исполнитель сбора глав (кандидат)

R1 e1dcf9ff: 12/13 SUCCESS; единственный FAIL — известный frozen Python baseline. Независимая ветка R3a от R1. Новый `fuul_collect_source --disposable-collection ROOT WORKER ORIGIN ACCOUNT PROJECT SOURCE LAYOUT INDEX...` связывает уже разработанный browser client, source parser, существующий эксклюзивный FixtureWriteSession с проверенной startup backup и существующий append-only storage transaction. Запрос ограничен девятью явными индексами контролируемого loopback origin, без живых сайтов/учётных записей. Проверка account/project/source, URL/domain, локального TOC и внешнего каталога до запуска; scope повторно проверяется внутри immediate transaction. Общий capture path не дублирует парсер и не заменяет прежний API. Ready/denied/empty результаты учитываются, но не подтверждённый текст не записывается. Новый executor подтверждает close receipt и успешный выход browser worker до первого append; ошибка протокола/close отменяет запись. Уже существующие главы, редактирования, переводы и source metadata сохраняются. Не считать подтверждённый exit доказательством производственного Chromium tree drain.

Добавить реальные Windows/Linux loopback испытания трёх layouts на оригинальной SQLite schema, повторный запуск, неизменность старых строк, readback первой startup backup, отказ при занятом desktop lease, неверных identity/binding, origin, повторяющихся индексах и отсутствующем marker. Оригинальный lower-level probe остаётся. Ни реальный GUI job lifecycle/отмена, ни внешний Cloudflare parity, ни замена ChromeDriver, ни production profiles в этом пакете не заявлены. Новый CI pending.

## R4a — проверяемый checkpoint и восстановление профиля (кандидат)

R2a #133 e4b41236 — 6/6 SUCCESS. R3a #134 8bf9f3c8 — 6/7 SUCCESS, единственный rustfmt diff; исправлен в 1d54b3ef. R4a отдельная ветка от R1, сохраняет принятый M06 restore journal, не дублирует SQLite backup/restore. В disposable twin после закрытия DB handles: checkpoint создаёт проверенный M06 ZIP и отдельный bounded metadata snapshot (Gemini settings, UI preferences, parser config, project glossary/maps, standalone queue_snapshot.db при наличии). Manifest связывает размер/SHA-256 архива и всех выбранных файлов. Restore-db проверяет полный DB inventory и отсутствие sidecars, затем использует M06 restore_offline; retained old DBs и journal не удаляются. Recover-db использует M06 journal даже при временно отсутствующем live DB. Ошибка и аварийный exit после первой замены проверяются независимым процессом; отказ при tamper и открытом WAL. Restore-files-preview восстанавливает только проверяемые metadata в новом отдельном каталоге, не переписывает working metadata. Synthetic rows/queue envelope, not full Python profile parity. Не утверждать power-loss durability, атомарный rollback DB+files, полный инвентарь EPUB/output/browser data или production worker quiescence. Настоящие данные/installer/channel остаются HOLD. Fresh CI pending.

## R1B — combined accepted local controls, source collection and recovery

Integrated exact reviewed heads #133 e4b41236b613e0abf8b3422dd54a3ed0dd9a095e (6/6 SUCCESS), #134 1d54b3ef22118c5db5ab3400fec71c14bfb31c8b (7/7 SUCCESS), #136 96aaeefcb89b592dbbefdc87da96ab4d5ff4307e (6/6 SUCCESS) above R1 e1dcf9ffed64a65d9cc17ea778076bb1cc48901d (12/13 SUCCESS; frozen Python baseline failure not waived). All nonoverlapping blobs retained exactly. The only code overlap is fixture_write.rs: R2a adds the project-controls module declaration; R3a appends its guarded collection methods. Both are retained without changing implementation. All three acceptance notes preserved. R3b #137 and R3c #138 not included: acceptance failures currently under repair. The three prior workflow results are component evidence, not proof of the combined head. Combined PR remains draft until fresh CI and scope review; no main merge, live profile, release trust, external collection or remote publish activation. Qt still needs an owned job lifecycle with explicit admission/cancel/drain; no default runtime switch.

## R3c — проверка подтверждённого плана публикации (кандидат)

Existing Rulate runner and Boosty controller already implement separate create/submit journals and remote receipt checks. Connect them to a common read-only review boundary rather than duplicate upload. New fuul_publication_preview query-only CLI returns a stable SHA-256 review fingerprint, selected account/book/source or creator/post identities, exact ordered prepared items, access flags/level price, chapter gaps and skipped items, schedule and body/revision hashes, not chapter bodies or credentials. Rulate requires every selected chapter ready and an explicit gap policy; Boosty reuses the original future schedule/access/ready selection. Reviewed runner entrypoints recompute the review immediately before invoking existing executor; changed content, account, options or schedule invalidate it. Fingerprint is not authorization; caller still owns explicit consent, exclusive writer lifecycle, correct authenticated browser profile. Query-only original Python schema acceptance verifies no publication row or event is written; stale and foreign reviews refuse. No real network submission, no actual GUI confirmation dialog or default production enablement. Fresh CI pending.

## R1B acceptance and R3c integration

#139 a956abcf: all eight integration workflows SUCCESS. #138 187c214f: all nine workflows SUCCESS including original-schema publication review. Integrate exact publication head as additional Git parent; only overlap is appended release documentation. Retain all other blobs unchanged. #137 remains excluded while full-XHTML provenance correction is tested. New integration SHA requires fresh CI. No production publication or main merge.

## R2b — первая управляемая задача Qt: сбор источника

#139 a956abcf: 8/8 SUCCESS. #138 187c214f: 9/9 SUCCESS, включён в #139 8437f347. #137 остаётся отдельно до приёмки исправления canonical full XHTML scope.

Добавлен настоящий асинхронный QProcess lifecycle для ранее принятого R3a collector. Только отдельный read-only desktop mode с явными absolute collector/worker, exact loopback origin, disposable marker; исключены fixture-write (занятый persistent writer), update-backend и installed health. Source action разрешён только для сохранённого проверяемого локального layout и ограниченного TOC. Rust сохраняет прежний one-shot API; events mode требует ordered ack после каждого capture boundary, затем после подтверждённого browser close непосредственно перед append. Cancel/EOF до commit не записывает пакет; после commit admission не обещать отмену SQLite. Qt отображает реальный progress и receipt только после нормального exit, держит modal owner, блокирует закрытие приложения во время задачи, повторный запуск при неясном exit, не посылает kill на обычный Stop. Update auxiliary check включает collection idle, при этом collection mode и update mode всё ещё намеренно несовместимы. Нет proof of Chromium tree drain при аварии и нет production authority. Acceptance: реальный native Qt → Rust → loopback browser → SQLite, cancel after first progress, confirmed completion, refreshed TOC, retained original rows. New CI pending; перевод/публикация ещё не привязаны к этому lifecycle.

R2b acceptance wiring: add explicit capture-cancel and final commit-boundary cancel tests to the existing native browser probe; check unchanged chapter rows. Browser-spike now also builds the same native Qt SDK/candidate as M08 on Windows/Linux and exercises actual GUI start, progress, Stop, cancelled receipt, repeated successful run, refreshed TOC and independent readback (two new rows, 12 old rows preserved, two startup snapshots). The browser workflow timeout is increased to 45 min solely to cover the added native Qt build, not to loosen protocol/transaction acceptance. UI stop awaits a bounded in-flight browser operation; ordinary close is not an immediate kill. No production mode activated.

R2b follow-up: 085a9eb7 native browser/Qt acceptance passed Linux including cooperative cancellation and verified SQLite readback. Windows direct controlled collector acceptance passed but real Qt test exited 116 without stage evidence. Preserve the known working installed browser cache environment in the explicit disposable GUI probe (application data root and temporary Chromium profile remain isolated), and export bounded stage, process state, terminal receipt and stderr on fixture failure. This environment adjustment is a hypothesis, not a confirmed Windows diagnosis; rerun both platforms. Split CLI validation from main (complexity 24 exceeded limit 20); retain all original argument and commit checks. No relaxed policy or timeout. Fresh CI pending.
