# Текущее состояние

Дата фиксации: 2026-12-08.

## Подтверждено
- M00: импортированы 828 исходных файлов (src, tests, scripts).
- Эталонный коммит: `1d137e2da8e8ede685e4194e6a45670ecd29a3a5`.
- CI импорта: [48036249129](https://github.com/Lalalalendia/fuul/actions/runs/48036249129), success.
- M01: локальные 25/25 reviewed tests PASS; 19 исходных замечаний checker (FAIL). [Доказательства](acceptance/M01-initial.md).
- M02/M03: 54 функциональные записи S2 и 246 сопоставленных деклараций; знаменатель не утверждён. [Карта](PYTHON_BASELINE.md).

## В работе
- [#1 / M01](https://github.com/Lalalalendia/fuul/issues/1): восстановление воспроизводимой среды и запуск тестов.
- [#2 / M02–M03](https://github.com/Lalalalendia/fuul/issues/2): инвентаризация функций и исторических контрактов, частично начата.
- [#3 / M04](https://github.com/Lalalalendia/fuul/issues/3): DomainOpenHealth lab PASS на обеих ОС; расширение стенда, [методика](acceptance/M04-lab.md).

## Метрики
| Метрика | Значение |
|---|---|
| Импорт исходников | 828/828 |
| Принятые этапы | 1/13 |
| Полный прогон Python | NOT RUN / не подтверждён |
| Количество функций | 54 записи S2; полный объём неизвестен |
| Локальные reviewed tests | 250 PASS (68 + 67 + 73 + 42, отдельные прогоны); 5 дополнительных Qt PASS на Windows |
| Несопоставленные декларации | 1175 (требуют изучения) |
| CI исходные 25 случаев | Ubuntu 25 PASS, Windows 24 PASS / 1 FAIL |
| CI расширенные 68 случаев | Linux 68 PASS, Windows 67 PASS / 1 известный FAIL |
| CI партия 67 | Linux/Windows 67 PASS |
| CI партия 73 | Linux/Windows 73 PASS |
| CI партия 42 | Локальный PASS, новый CI ожидается |
| Qt startup | Windows PASS дважды: empty-profile Qt 6.12.1; 5 pacing tests PASS |
| Риск восстановления SQLite | [#4](https://github.com/Lalalalendia/fuul/issues/4): Windows open handle / неатомарность набора БД |
| Исходный архитектурный checker | FAIL: 19 замечаний |
| Изучено / реализовано / принято функций | Не рассчитывается до фиксации реестра |
| Подтверждённый Rust-паритет | M04 lab: 8650 состояний на ОС без расхождений; production-функции не приняты |
| Автообновление FUUL | Не реализовано |

## Следующее действие
M01/M02: 4 партии, дальнейшая классификация тестов и optional runtime dependencies; #4 остаётся открытым. M04: DomainOpenHealth PASS; watchdog/Chromium marker lab добавлен, новый CI ожидается. [Пакет 4](acceptance/M01-batch4.md). [Расширенные доказательства](acceptance/M01-expansion.md). Не выдавать статический анализ за исполнение тестов. Исходные дефекты и ограничения окружения фиксировать отдельно.

Обновление статуса: в том же PR, который изменяет проверяемый этап или реестр. Состояние исполнения CI берётся из CI, не из предположений.
