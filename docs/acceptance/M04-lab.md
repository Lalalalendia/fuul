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
