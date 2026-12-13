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

## R3a — исполнитель сбора глав (кандидат)

R1 e1dcf9ff: 12/13 SUCCESS; единственный FAIL — известный frozen Python baseline. Независимая ветка R3a от R1. Новый `fuul_collect_source --disposable-collection ROOT WORKER ORIGIN ACCOUNT PROJECT SOURCE LAYOUT INDEX...` связывает уже разработанный browser client, source parser, существующий эксклюзивный FixtureWriteSession с проверенной startup backup и существующий append-only storage transaction. Запрос ограничен девятью явными индексами контролируемого loopback origin, без живых сайтов/учётных записей. Проверка account/project/source, URL/domain, локального TOC и внешнего каталога до запуска; scope повторно проверяется внутри immediate transaction. Общий capture path не дублирует парсер и не заменяет прежний API. Ready/denied/empty результаты учитываются, но не подтверждённый текст не записывается. Новый executor подтверждает close receipt и успешный выход browser worker до первого append; ошибка протокола/close отменяет запись. Уже существующие главы, редактирования, переводы и source metadata сохраняются. Не считать подтверждённый exit доказательством производственного Chromium tree drain.

Добавить реальные Windows/Linux loopback испытания трёх layouts на оригинальной SQLite schema, повторный запуск, неизменность старых строк, readback первой startup backup, отказ при занятом desktop lease, неверных identity/binding, origin, повторяющихся индексах и отсутствующем marker. Оригинальный lower-level probe остаётся. Ни реальный GUI job lifecycle/отмена, ни внешний Cloudflare parity, ни замена ChromeDriver, ни production profiles в этом пакете не заявлены. Новый CI pending.
