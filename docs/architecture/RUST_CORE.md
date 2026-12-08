# M04/M05 — первый переиспользуемый кандидат Rust

Статус SOURCE-002: LIBRARY_PARITY_PASS (CI 48050574848). SOURCE-001 typed order policy: TYPED_POLICY_PARITY_PASS (CI 48051418727). Это библиотека-кандидат, не готовая подсистема и не решение об архитектуре всего приложения.

## Границы

- `rust/crates/source-core` — без I/O, внешних зависимостей, Qt, браузера, глобального состояния, async runtime и доступа к данным.
- `rust/crates/parity-runner` — адаптеры протокола сравнительного тестирования, импортируют ровно тот же library code; бизнес-логики в них нет.
- Исторические lab-файлы остаются в Git и не считаются второй production-реализацией.
- Владелец batch создаёт DomainOpenHealth один раз на batch; не превращать его в глобальный blacklist. Watchdog принимает время и fingerprint от caller, не выбирает часы самостоятельно. Ошибки Chromium классифицируются по исходному приоритету маркеров.

## Явные границы эквивалентности

Python поддерживает произвольные объекты/целые числа и возвращает ссылку на mutable state; Rust API принимает &str, i64, u64 и возвращает копию состояния, watchdog принимает PartialEq fingerprint. В проверенных местах batch_catalog_worker.py состояния читаются непосредственно после операции, но полный аудит caller semantics ещё необходим. Не утверждаем полную Unicode-эквивалентность между версиями Unicode и произвольными Python-объектами. Проверить typed caller contract до S5. Выбор 1.85.1 соответствует предыдущему lab и не означает окончательное MSRV. Нет внешних Cargo dependencies; lock проверяется --locked --offline.

## Допуск

1. Cargo test и сборка на Windows/Linux.
2. Те же исходные fixture и oracle, что в принятых M04 lab: 8 650 domain states, 14 049 watchdog states, 692 marker results; сохранять отрицательные контроли.
3. Только после CI зафиксировать кандидата как реализованный; не переносить SOURCE-002 в S5/S7 до проверки caller/worker integration, Unicode, других типов ошибок и полного пользовательского сценария.
4. Решения по GUI, БД, browser automation, HTTP, updater и runtime принимаются отдельно, по контрактам.

## SOURCE-001: typed chapter-order boundary
Чистый модуль `source-core/src/chapter_order.rs` принимает извлечённые числа и опциональный chapter_index, возвращает все семь полей анализа плюс перестановку исходных row indices и точную строку ошибки. Отсутствующие/неположительные номера помечаются -1; для block нужны все положительные уникальные числа и инверсия, для reorder дополнительно >=3 строк и непрерывность. Повторные, сбросы томов, смешанные заголовки не сортируются автоматически. Перестановка ссылок сохраняет payload, не заменяет содержание главы. Диагностика сохраняет первые восемь несовпадений, fallback на позицию при index=0/None. Проверка непрерывности использует соседние числа вместо выделения списка всего диапазона; огромные разрывы тестируются отдельно, не выдаются за Python parity. Новый Rust runner сравнивается с реальным Python chapter_order.py и chapter_titles.py на исчерпывающих коротких последовательностях и детерминированных случайных fixtures. Rust title parsing (в том числе Unicode/NFKC/словесные русские числительные), SQLite/EPUB и lifecycle preflight остаются вне этого пакета. Типы i64 не заменяют произвольные Python integers без отдельной проверки. Сборка и сравнение подтверждены на обеих ОС; [доказательство](../acceptance/M04-chapter-order.md).

## SOURCE-001: raw title number candidate (branch only)
Candidate uses exact direct dependencies regex 1.11.1 and unicode-normalization 0.1.23; transitive Cargo.lock resolved identically on Linux and Windows; locked CI PASS. CPython 3.13.5 uses Unicode 15.1.0; decimal zeros taken from that table, Russian words from all five original dictionaries (125 entries), NFKC then shell trimming, numeric template precedence, explicit word boundaries and Russian word fallback. i64 overflow is an explicit typed error, not a silently missing number. Full Unicode table identity is not assumed; fixture exercises all CPython decimal blocks and mixed-language title forms. Linux discovery resolved Cargo.lock and 8,354 title cases passed, 17/17 Rust unit tests; the exact lock is now committed. Regular CI fetches locked dependencies and compiles/tests offline. Windows and standard locked CI passed; PR #5 merged into main. No production GUI, EPUB, DB or browser integration.

Discovery evidence: [48053573927 Linux](https://github.com/Lalalalendia/fuul/actions/runs/48053573927/job/147433211883). Candidate 807237c61dcebf6b1a3f702807d88273212deb01; seed 20261211; fixture SHA256 868261f3d501b540806dca8e8b54ce32633315aa373b03d7dc5ed5d73007ec52; 8354 comparisons, no mismatch, deterministic repeats and negative controls PASS. Windows discovery was not yet confirmed when the Linux-generated lock was committed. Do not assume complete Unicode parity from this finite test set.

[Locked cross-platform acceptance](../acceptance/M04-title-number.md). The accepted scope remains finite raw titles and typed order policy, not production TOC/EPUB integration.
