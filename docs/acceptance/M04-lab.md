# M04 — прототип дифференциального стенда

Статус: ACTIVE, первый лабораторный CI PASS на обеих ОС. Задача [#3](https://github.com/Lalalalendia/fuul/issues/3).

Объект: узкая часть SOURCE-002, DomainOpenHealth. Не включает PageActivityWatchdog, browser error classification и интеграцию реального приложения. Лабораторный Rust-файл в tools/migration/parity не выбирает production GUI/архитектуру и не считается принятым переносом.

Метод:
- Реальный код Python из зафиксированного baseline загружается как отдельный модуль.
- Одинаковая детерминированная последовательность операций передаётся Python и независимому Rust-процессу; порог, сброс, alias, разделение доменов, независимость batch и default/floor.
- Сравнивается каждое полное наблюдаемое состояние: consecutive_failures, successes, blocked. Без нормализации результатов, кроме разделителей строк. Протокол ограничен ASCII, целыми порогами, короткими сериями.
- Повторяемость каждой реализации и отрицательный контроль (изменённый результат, пропущенная/лишняя строка).
- SHA исходника, кандидата, fixture, seed, версия компилятора, полные выходы и первый mismatch сохраняются в артефакте.
- Linux/Windows CI; Rust 1.85.1 выбран только для воспроизводимости лаборатории. Не окончательный выбор MSRV.

Приёмка: оба jobs должны реально исполнить скомпилированный Rust и совпасть с Python; любое расхождение расследуется. Даже успешный лабораторный результат не поднимает SOURCE-002 до S5: остаются другие ветви и интеграция.

## Результат первого лабораторного CI
[48046733886](https://github.com/Lalalalendia/fuul/actions/runs/48046733886), кандидат `b72b1fe687dc9058f2316ffab5b7fd45485f8718`: [Windows job](https://github.com/Lalalalendia/fuul/actions/runs/48046733886/job/147409717158), [Linux job](https://github.com/Lalalalendia/fuul/actions/runs/48046733886/job/147409717383). Оба PASS. Seed 20261208; fixture SHA256 c7712153fa775db398f35a5537fce189248c4facb754c3d4c7d427771b8bce0f; source SHA256 3554911040e321bf858f7391ad47ca6a47a7e96f1bbe92c4e7e61bca41f1242f. На каждой ОС 8796 операций, 8650 совпадающих состояний, оба запуска кандидата exit 0, repeated=true, negative controls PASS, first mismatch=null. SHA кандидата Windows 890a67b8970b7bbe87fb2a1ca5684561e41a44822ece3b3bc6dada07b14ec3b5; Linux e32027a4b88cc8a05771831f1aae2a40819d85404fca8b2267775d9b5492cc8b. Ни одна production-функция не получает S5 только по этой проверке.

## Расширение лаборатории (ожидает CI)
Добавлены независимые кандидаты watchdog + Chromium error markers: конечные времена и timeout, default/floor, граничное равенство, смена fingerprint, обратное время, независимость сессий; стабильные маркеры и их приоритет, URL/HTML, локализованный текст, Unicode вокруг ASCII-маркеров, отсутствие совпадений и разрыв маркера между URL и HTML. Wire кодирует строки UTF-8 hex; tuple/None fingerprints кодируются однозначным JSON для ограниченного набора fixture. Python выполняет оригинальные методы, не копию. Сохраняются fixture/output hashes и негативные проверки. Новая матрица 2 алгоритма × 2 ОС. До CI результата статус NOT RUN; не утверждаем полную Unicode-эквивалентность или реальную работу Chromium.

## Результат расширенного лабораторного CI
[48048346303](https://github.com/Lalalalendia/fuul/actions/runs/48048346303), кандидат `2e3964deee011fea6bd95bf3c4aa49eda261cde4`: 4/4 SUCCESS. Watchdog/markers: [Linux](https://github.com/Lalalalendia/fuul/actions/runs/48048346303/job/147415257692), [Windows](https://github.com/Lalalalendia/fuul/actions/runs/48048346303/job/147415258173). На каждой ОС 14 888 операций, 14 049 watchdog states и 692 marker results, расхождений нет; повторяемость и отрицательные контроли PASS. Seed 20261209, fixture SHA256 1d338540ea41b8833d235a052c033c82dbc67e3253d6cfb4e47d4be22f996592, oracle SHA256 3554911040e321bf858f7391ad47ca6a47a7e96f1bbe92c4e7e61bca41f1242f. Candidate SHA256 Linux ba4d5715c6edb99cfee8641dc08a1badd67cd57dafd13d1b0fec73d8f0d227ab, Windows 5f605b7cfd09b58614c1d3e29f4722568f8287407cf04534548b4079a978f785. Узкая проверка алгоритмов, не интеграция браузера; SOURCE-002 не повышается до S5 автоматически.
