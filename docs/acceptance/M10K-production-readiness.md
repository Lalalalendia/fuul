# M10K1 — аудит готовности производственного автообновления

Дата проверки: 2026-12-13. Кандидат: PR #131, `42d0ef5d0af63c1865bb6ca86079a6fa43f1c3ae`. Целевая ветка: `migration/m08-card-translation-editor` (#130, `e380f969`), не main. #129 и #131 остаются открытыми draft; #130 открыт. Не считать stacked PR принятым main.

**Решение: production HOLD.** Отдельно различать принятую лабораторную реализацию M10, готовность полного Rust-приложения и разрешение реальной публикации. Не вычислять процент готовности по числу workflow.

## Подтверждённые результаты

- `c602d588`: все семь workflow SUCCESS, в том числе [реальная Qt установка/откат Windows/Linux](https://github.com/Lalalalendia/fuul/actions/runs/49044342024), [подписанная многоплатформенная сборка](https://github.com/Lalalalendia/fuul/actions/runs/49044342060), [подписанные транзакции](https://github.com/Lalalalendia/fuul/actions/runs/49044342022), [архитектурная проверка](https://github.com/Lalalalendia/fuul/actions/runs/49044342018).
- `42d0ef5d`: [архитектура](https://github.com/Lalalalendia/fuul/actions/runs/49045481475), [транзакции и имитация удалённой приёмки](https://github.com/Lalalalendia/fuul/actions/runs/49045481451), [Qt updater](https://github.com/Lalalalendia/fuul/actions/runs/49045481447), [backup](https://github.com/Lalalalendia/fuul/actions/runs/49045481453), [Rust core](https://github.com/Lalalalendia/fuul/actions/runs/49045481449) SUCCESS; M08 и combined candidate выполнялись в момент проверки. Не переносить статус старого SHA на новый.
- M10H: подтверждение нового окна по nonce/версии, сохранение прежней версии, откат после доказанного завершения процессов, в пределах disposable read-only профиля.
- M10I/J: независимая подпись и проверка обоих архивов, CI с временными ключами, офлайн signing/review, проверка правил draft/promote на имитации удалённой стороны. Реальной публикации нет, состояние GitHub immutable-release settings не подтверждено.

## Блокирующие критерии

| ID | Приоритет | Текущее ограничение / исходный контракт | Критерий закрытия |
|---|---|---|---|
| PROD-01 | P0 | `fuul_update_install.rs` допускает только --disposable-installation; `transaction/layout.rs` требует fixture marker. Стабильный launcher не входит в distributable установщик. | Настоящий install root и отделённый data root, bootstrap/launcher вне current, проверенная identity, локальный lock и отсутствие fixture-authority в production. Установка на чистой Windows/Linux. |
| PROD-02 | P0 | `installed/profile.rs` требует одно закрытое SQLite-хранилище, отсутствие WAL/SHM/journal и неизменный hash. Не является lifecycle рабочей БД. | Полный перечень файлов и БД, запрет конкурентного записи/второго экземпляра, проверенное предобновленческое резервирование, recovery при неполном наборе и восстановление совместимости после миграции. Сохранить настройки/книги/глоссарии/очереди. Сравнить Python-эталон и M06. |
| PROD-03 | P0 | `owned_read_process.h` охватывает локальных query-only помощников. Производственные браузерные, переводческие, публикационные операции не допущены. | Единый owner lifecycle всех реальных workers; запрет новых задач при drain, сохранение очередей и подтверждённое завершение, отсутствие orphan-процессов. Проверить отмену/занятость и отказ от обновления без quiescence. Не менять Playwright без подтверждённого паритета, в том числе Cloudflare. |
| PROD-04 | P0 | `updater/bridge/session.rs` создаёт controller с current=current floor; wire protocol не предоставляет apply/handoff. `run_prepared` принимает локальные offline packages с fixture key. | Стабильный supervisor владеет доверенным persistent floor и sealed VerifiedPackage; проверка и загрузка из фиксированного источника, одноразовое согласие, закрытие старых процессов и apply без передачи произвольного пути, ключа или URL. |
| PROD-05 | P0 | Cold recovery и live HOLD есть в лаборатории; производственный restore/writable migration, очистка и bounded retained history не приняты. | Испытания аварий на всех durable границах реального launcher, ENOSPC, отказ записи, активный процесс, некорректный journal, SQLite backup/restore. Не перемещать живую установку. Сохранить последнюю проверенную версию и данные. |
| PROD-06 | P0 | `trust.rs` pin None, временные ключи только CI. | Независимая церемония ключа владельца, проверка отпечатка и явная фиксация публичного ключа в отдельном PR. Сетевой канал остаётся отключён до PROD-01–05, 07–09. |
| PROD-07 | P0 | M10J1 компилирует реальные кандидаты, но Linux использует системную Qt, Windows не упаковывает compiler runtime. Нет distribution bootstrap или production browser sidecars. | Полный состав финального продукта, версия всех бинарников, runtime/лицензии, Windows/Linux clean-machine acceptance. Не выдавать CI artifacts за релиз. |
| PROD-08 | P0 | M08/M09, весь Python/Rust functional parity и реальный writable UI не приняты. | Закрыть функциональные ID по основному roadmap; контрольный E2E чтение/редактирование/перевод/сбор/публикация; проверка сохранённых рабочих данных. Подтвердить стратегию браузера. |
| PROD-09 | P0 | GitHub Releases пуст при предыдущей проверке; immutable/protected configuration не проверена. | Владелец подтверждает защищённый тег и неизменяемость релиза; подписывает final accepted build, проверяет draft bytes и post-publish latest. Повторная проверка не заменяет ручное одобрение. |

## Следующие пакеты (в порядке зависимостей)

1. M10K2 / PROD-01+02: контракт install/data root и совместное владение рабочим профилем. Сначала disposable writable twin с настоящей схемой, валидными БД, WAL и копией очередей; явно разрешённая тестовая запись. Сбой не должен повредить ни приложение, ни профиль. Без допуска настоящих данных до доказательств.
2. M10K3 / PROD-03+04: единый lifecycle и передача подтверждённого обновления от Rust updater к стабильному supervisor; подключить persistent floor. Параллельно завершать M08/M09.
3. M10K4 / PROD-05+07: настоящая дистрибуция, аварийная приёмка и чистая машина; проверка ресурсов и sidecar. Отдельно закрыть PROD-08 по основному плану.
4. M10I2 / PROD-06 и M10J2 / PROD-09: действия владельца, отдельная активация сетевого канала после полного допуска. Первый публичный релиз только после acceptance всех блокеров.

## Исполняемый guard M10K1

В текущем пакете вводится независимое условие STABLE_CHANNEL_ENABLED=false. Подстановка ключа без отдельного активационного решения не включает сеть: common readiness predicate используется в публичном API, JSONL bridge и непосредственно перед HTTP. Unit тестирует 8 комбинаций key/native/enabled; актуальный процесс-level bridge test уже проверяет HOLD и отказ apply/claim. Новый тест actual installer binary проверяет отказ production-like CLI, неразрешённого install root, непомеченного data root и неверного маркера на временных файлах и БД с контролем неизменных байтов. Никаких пользовательских профилей. CI новых проверок не подтверждён на момент отправки.

Источник полномочий: ни наличие ключа, ни успешная лаборатория, ни mock promotion review не разрешают запуск production.

## M10K2a — подготовка записываемого профиля

Коммит 8b74f072: 6/7 workflow SUCCESS, M10 signed updater transaction (49046247725) Windows FAIL при удалении временной БД из-за незакрытого Python sqlite3.Connection; Linux SUCCESS. Исправить фактическое закрытие обоих соединений через contextlib.closing, не отключать cleanup и не подавлять ошибки.

Добавлен отдельный Rust executable fuul_update_profile_lab --disposable-profile-twin ROOT hold|backup. Это изолированная подготовка PROD-01/02, не установщик. Install/data — два фиксированных обычных sibling-каталога с разными marker leases, data соответствует имени каталога оригинального Python приложения. Блокировки удерживаются до конца операции; конкурентный экземпляр не допускается. Проверяются ожидаемые каталоги, ограниченная глубина/число путей, отсутствие links/reparse и pending recovery. Используется существующий M06 SQLite Backup API + проверенный ZIP, без raw-копирования WAL, перезаписи архива или изменения current. Сверка состава БД, manifest, SHA-256 и source signature до/после. Нет допуска реальных профилей, миграций, restore, production key или сети.

Новый process-level CI probe создаёт три реальные SQLite БД с синтетическими строками, подтверждёнными, но ещё не checkpointed в WAL; временно оставляет idle connection исключительно для проверки чтения WAL. Python независимо открывает каждую сохранённую БД и сравнивает строки/целостность. Проверяются отказ без маркера, конкурентные leases, незавершённое восстановление, отсутствие перезаписи, неизменность current, settings, UI preferences и opaque queue fixture. Это НЕ доказательство полного schema/functional parity, drain реального writer или резервирования не-DB файлов. Следующий пакет: реальные схемы/очереди и metadata, checkpoint/close cooperating writer, проверяемое восстановление и отказ при аварии. Новые испытания ещё не приняты.

## R4a — расширение M10K2 на закрытый профиль

Новый closed checkpoint связывает проверенный M06 database archive и выбранные файлы настроек, карт, глоссариев и standalone queue snapshot SHA-256 manifest. Отдельная операция restore-db использует существующую M06 транзакцию; recovery journal сохраняется. Проверить успешное восстановление, отказ при WAL, обычную ошибку и отдельный process exit после первой замены, startup recovery и повторную проверку журналов. Metadata восстановить только в новый preview-каталог с точным readback; не выдавать это за полное восстановление настоящего профиля. Нужны полный инвентарь пользовательского контента, реальный writer lifecycle, атомарное согласование DB+files, production install root, power-loss acceptance и перенос этой операции в стабильный supervisor. Новый CI pending.

## R-FIN3B — стабильный launcher в комплекте кандидата

Новый режим `--installed-fixture OP [VERSION]` определяет корень по расположению собственного executable, а не по рабочему каталогу или пути от Qt. Сохраняются маркеры disposable, lock, проверка подписей, журнал версий и production HOLD. Старый явный лабораторный режим сохранён для совместимости испытаний. Native combined candidate переносит launcher отдельным файлом вне обновляемого архива, связывает SHA-256 с build receipt и проверяет отказ реального бинарника в непомеченном корне. Двухверсионный Qt probe использует этот же режим, проверяет сохранность launcher после подтверждения/отката и отсутствие launcher в current. CI pending. Launcher пока работает только с read-only лабораторным профилем; не заявлять закрытие PROD-01/03/04/07. Production bootstrap/signing, writable handoff, независимый data root, runtime/лицензии и clean-machine acceptance остаются открыты.
