# Текущее состояние

## P09 — заморозка функциональности (2026-12-17)

По решению владельца дальнейшее развитие авторежима прекращено. Сохраняются существующие ограничения и защитные механизмы; новые функции не входят в критический путь. Только блокирующие исправления, приёмка, поставка и выпуск. См. [актуальный план финального релиза](acceptance/RELEASE-freeze.md). Все прежние результаты относятся к указанным SHA. Production HOLD до выполнения release gates; автоматическое обновление не активировано.

## Актуальный срез: 2026-12-17

Единый main-based [PR #154](https://github.com/Lalalalendia/fuul/pull/154). P08I (`8231a2c9`): 11/13 SUCCESS, реальная нативная проверка Windows/Linux прошла перенос Erolate SQLite, локальные действия Qt, сопоставление, Python HTML/hash и мониторинг источника после перезапуска. Два FAIL: rustfmt и frozen Python baseline Windows (#4). P08J (`c107517d`): 8/13 SUCCESS, 3 выполняются, Repository rules (сложность одной функции, шесть rustfmt) и baseline FAIL на момент проверки; Rust core подтвердил сохранение WAL-намерения после переоткрытия. P08K (`b244b085`) внесён в рабочую ветку; CI не зарегистрирован на момент проверки. Содержит пакетную отправку до 32 глав, Qt, read-only сверку и тест принудительного завершения процесса. P08L (`6d6c6765`): 6/13 SUCCESS, пять workflow остановлены на E0603 (private open_read_only), Repository rules — два fanout, цикл из двух рёбер и два rustfmt, отдельный Python baseline FAIL. P08M исправляет доступ к SQLite узким recorded-only API, разделяет модули и применяет точные rustfmt hunks. P08M: аудит подтвердил 0 циклов, остался один fanout 10 > 8 и два rustfmt. P08N выделяет общий маршрутизатор Erolate и применяет точные исправления. Приёмка нового SHA обязательна. Все новые результаты привязаны к своим SHA, не считать добавленные испытания пройденными до CI. Фоновая автоматизация, полный функциональный знаменатель, реальные внешние сценарии, чистая установка и production release gates требуют отдельной итоговой сверки. См. PRODUCT_ACCEPTANCE.md. Никаких реальных платных запросов/публикаций, main не изменён. Production HOLD.

## Актуальный срез: 2026-12-14

См. [оперативную матрицу G01–G14 и пять оставшихся крупных пакетов](ROADMAP.md#оперативная-матрица-готовности-и-критический-путь-2026-12-14). Проверенные точные кандидаты: #132 12/13 (frozen Python baseline FAIL), #135 6/7 (3 hard architecture violations, 2 rustfmt; не интегрирован), #139 9/9, #140 6/6, #141 `7ec54aff` 6/7 (все функциональные workflow SUCCESS, только rustfmt FAIL, hard debt/cycles/fan-out 0). Все открыты. `main` = `139cc8bd`, интеграционный head впереди на 157 коммитов. Старый показатель 3/7 больше не используем: 7/14 изолированных результатов подтверждены, 4 частично реализованы, 3 открыты; 50% принятых результатов, условный индекс 64,29% при B=0,5. Это не доля функционального паритета (реестр 103 S2, denominator=null) и не готовность production-релиза (HOLD). Новый коммит актуализации содержит только документацию и точное исправление rustfmt из run 49168362923; его CI требует самостоятельной проверки.

## R-FIN1–3 — единый кандидат #142 (14.12.2026)

- Объединены #132–141 и ручной глоссарий. Первая интеграция `1f0ea72c`: 10/13 SUCCESS, Repository rules FAIL (fan-out глоссария), 2 queued. В `04a08290` hard debt=0, циклы/fan-out=0, 3 rustfmt (run 49174998248), точные исправления включены в текущий пакет; новый CI обязателен.
- R-FIN2: добавлены native Rulate/Boosty recorded-only review, подтверждение, остановка, существующие SQLite settlement. Реальные сайты не вызывались; не считать G08 принятым до свежего CI и действующего браузерного подключения.
- R-FIN3: управляемая disposable-сессия с отдельной блокировкой владельца, общим writer lease на время конкретной записи и кооперативным закрытием. Не production supervisor и не установщик; G11 остаётся B. CI включает общий native сценарий manual write между двумя публикационными очередями.
- G01–G14: индекс остаётся 64,29% до доказательств, 7/14 изолированных A. Не переносить успешные статусы на новые SHA. Реальный функциональный паритет ещё не посчитан; production HOLD.

## Исторический срез и журнал (2026-12-08 и последующие записи)

Дата фиксации: 2026-12-08.

## Подтверждено
- M00: импортированы 828 исходных файлов (src, tests, scripts).
- Эталонный коммит: `1d137e2da8e8ede685e4194e6a45670ecd29a3a5`.
- CI импорта: [48036249129](https://github.com/Lalalalendia/fuul/actions/runs/48036249129), success.
- M01: локальные 25/25 reviewed tests PASS; 19 исходных замечаний checker (FAIL). [Доказательства](acceptance/M01-initial.md).
- M02/M03: 103 записи S2 и 537 сопоставленных деклараций; знаменатель не утверждён. [Карта](PYTHON_BASELINE.md).

## В работе
- [#1 / M01](https://github.com/Lalalalendia/fuul/issues/1): восстановление воспроизводимой среды и запуск тестов.
- [#2 / M02–M03](https://github.com/Lalalalendia/fuul/issues/2): инвентаризация функций и исторических контрактов, частично начата.
- [#3 / M04](https://github.com/Lalalalendia/fuul/issues/3): DomainOpenHealth + watchdog/markers lab PASS на обеих ОС; расширение стенда, [методика](acceptance/M04-lab.md).

## Метрики
| Метрика | Значение |
|---|---|
| Импорт исходников | 828/828 |
| Принятые этапы | 1/13 |
| Полный прогон Python | NOT RUN / не подтверждён |
| Количество функций | 103 записи S2 (включая внутренние контракты); полный объём неизвестен |
| Локальные reviewed tests | 542 PASS (68 + 67 + 73 + 42 + 105 + 67 + 120, отдельные прогоны); 1 Qt-dependent skipped locally (fails in Qt CI on incomplete fixture); 5 дополнительных Qt PASS на Windows |
| Несопоставленные декларации | 884 (требуют изучения) |
| CI исходные 25 случаев | Ubuntu 25 PASS, Windows 24 PASS / 1 FAIL |
| CI расширенные 68 случаев | Linux 68 PASS, Windows 67 PASS / 1 известный FAIL |
| CI партия 67 | Linux/Windows 67 PASS |
| CI партия 73 | Linux/Windows 73 PASS |
| CI партия 42 | Linux/Windows 42 PASS |
| CI партия 105 | Linux/Windows 105 PASS |
| CI партия 67 (Boosty/orchestration) | Linux/Windows 67 PASS |
| CI партия 121 (translation/glossary/exchange) | Linux CI 120 PASS + 1 Qt-dependent SKIP; Windows/Linux 120 PASS + 1 Qt SKIP each; Qt-enabled original test FAIL (incomplete fake) |
| Qt startup | Windows empty-profile startup and 5 pacing tests PASS; separate glossary provenance fixture FAIL |
| Риск восстановления SQLite | [#4](https://github.com/Lalalalendia/fuul/issues/4): Windows open handle / неатомарность набора БД |
| Исходный архитектурный checker | FAIL: 19 замечаний |
| Изучено / реализовано / принято функций | Не рассчитывается до фиксации реестра |
| Подтверждённый Rust-паритет | M04 lab: 8650 domain states + 14049 watchdog states + 692 marker results на ОС, 4/4 CI PASS; reusable core 2/2 PASS; 6 unit tests + 23391 comparisons per OS; SOURCE-001 typed order + title extraction PASS; PR #5 merged; 31 unit tests PASS after PR #10; offline restore 9/10 checks (Linux/Windows); individually accepted 39399 source comparisons, 17 readonly, 13 snapshot, 22 archive and 845 policy cases per OS; production-функции не приняты |
| Автообновление FUUL | PR #131: c602d588 7/7 SUCCESS (signed local disposable install, live handoff, rollback and combined Windows/Linux candidate); 42d0ef5d 5/7 SUCCESS, two workflows running at audit; production HOLD. [M10K1 readiness audit](acceptance/M10K-production-readiness.md). |
| M06 storage | PR #6–#10 merged; offline restore PASS; project-store PR #11 accepted; chapter persistence PR #12 accepted; source binding and automation PR #13 merged (33 unit tests, 97 operations, 9 expected errors, 8 matching tables per OS, [CI](https://github.com/Lalalalendia/fuul/actions/runs/48069025352)); book/document/ready-translation PR #14 merged (66/66 per OS, CI 48076145236); startup lifecycle open |

## Следующее действие
M01/M02: 7 партий, дальнейшая классификация тестов и optional runtime dependencies; #4 остаётся открытым. M04: обе лаборатории PASS на обеих ОС; переиспользуемый Rust core PASS ([приёмка](acceptance/M04-core.md)); SOURCE-001 typed order/title PASS ([приёмка](acceptance/M04-title-number.md)), [границы](architecture/RUST_CORE.md); интеграция не начата. [Пакет 8](acceptance/M01-batch8.md). M06: read-only accepted in limited scope; SQLite snapshot/native ZIP and pure policy accepted; offline restore accepted; move to application repository operations in larger packages; production startup integration remains separate. [Design](architecture/STORAGE_COMPATIBILITY.md). Не выдавать статический анализ за исполнение тестов. Исходные дефекты и ограничения окружения фиксировать отдельно.

Обновление статуса: в том же PR, который изменяет проверяемый этап или реестр. Состояние исполнения CI берётся из CI, не из предположений.

- M07 file export PR #15 merged: 71/71 per OS, 3 EPUB round trips, CI 48077062692; local source identity/URLs, TXT wizard materialization and structure editing, EPUB 2 export with resource preservation; catalog database export and EPUB updater still open.

- M07 chapter exchange PR #16 merged: 76/76 per OS, 4 formats, 8 paired import scenarios; CI 48079620930.

- M07 catalog/EPUB updater PR #17 merged: 47/47 per OS, CI 48080485768; read-only multi-catalog export and staged EPUB replacement. TXT automatic marker discovery/renumber and final publishing transformation still open.

- M07 text/publish PR #18 merged: 168/168 per OS, CI 48084246283; automatic TXT marker scoring, native renumber, publish payload and duplicate-leading-title transformation. Optional recognizers and arbitrary malformed markup not accepted.

- M07 translation/glossary PR #19 merged: 172/172 per OS, CI 48085558556; evidence-backed discovery/canonization, enforcement/promotion, merge and prompt composition. Versioned chapter context, semantic preflight persistence, providers and execution remain open.

- M07 translation-context PR #20 merged: 96/96 per OS, CI 48089292752; exact matcher, chapter glossary versions, authority/context conflicts, bounded continuity, snapshot freshness and context prompt.  prepared source unit parsing, semantic response validation/ledger and providers remain open.

- M07 prepared-source PR #21 merged: 374/374 per OS, CI 48097560343; DOM slots, immutable snapshots, source noise policy, provider markers, atom protocol and debt packing.  media/link placeholders, prepared-cache orchestration, semantic preflight ledger, provider response reconciliation and execution remain open.

- M07 translation-coverage PR #22 merged: 325/325 per OS, CI 48100562616; response reconciliation, scoped checkpoint/rebind and repair, source-aware cleanup and document provenance.  final DOM render, adjacent contamination detection, semantic preflight persistence, placeholders, cache orchestration and providers remain open.

- M07 translation-render PR #23 merged: 216/216 per OS, CI 48105547668; source-owned DOM render, original SequenceMatcher-compatible contamination and media recovery. Full quality gates, cross-job coordinator integration, prepared cache and semantic preflight remain open. Python remains the reference; tests execute original functions.

- M07 quality/pipeline PR #24 merged: 230/230 per OS, CI 48106718203; structural QC, publication gate and connected recorded-response chapter workflow. No paid calls, database commit or GUI; terminology morphology, semantic preflight ledger, provider adapters and persistent executor remain open.

- Architecture rollout: TOR-style Rust file/function/fan-out/complexity/dependency budgets, AST-based module graph, owner boundaries and monotone existing-debt gate against accepted main 5648214f and PR base. Candidate CI pending. Mechanical rustfmt and targeted decomposition are separate from behavior ports; original Python frozen.

- Initial repository audit 48109267808: 60 Rust files, 57 existing hard violations (28 complexity, 12 function lines, 6 cyclic edges, 5 file lines, 4 module boundaries, 1 fan-out, 1 wildcard), 142 warnings, zero new violations. Scanner tests and Clippy correctness passed. Mechanical pinned-rustfmt output for 59 files committed as 6fc13397. Strict all-file formatting gate and full parity rerun pending; no Python changes.

- Architecture HTML decomposition candidate: extracted neutral fragment tree/navigation, immutable text slots, provider markers, media/link recovery and code-point splitting from publish_text; original publisher API retained. Removes source_snapshot/publish_text dependency cycle and isolates HTML from translation policy. No intended behavior changes; strict architecture and Python parity pending.

- Repository rules PR #25 merged: all strict checks passed, 60 files, 57 existing hard violations, 142 warnings, zero new violations and zero formatting drift (CI 48109819398; full parity CI 48109819468). Baseline unchanged. HTML extraction is the first debt reduction package.

- Architecture QC/coverage decomposition candidate: stable public APIs; chapter checks split by diagnostic groups, project QC and shared report signatures separated; provider wire parsing, immutable coverage model, reconciliation, checkpoint scope, repair and provenance isolated. No changes to thresholds, order, original Python or comparative scenarios. Architecture and parity CI pending.

- Architecture #26 merged (48 existing violations, zero new violations or format drift; CI 48111302073 / 48111302078). Catalog/exchange decomposition candidate: connection base and explicit SQL imports, separate catalog read/link/funnel/portfolio/export, common chapter exchange identity with separate DOCX/ZIP codecs and DOCX reimport planning, final target materialization isolated from chapter orchestrator. Python baseline and public interfaces preserved. Dependent on #28 acceptance; architecture and parity pending.

- Architecture #28 and #30 merged: 24 violations remain (5 function length, 17 complexity, 2 module boundaries); zero file-size, fan-out, cycle, wildcard or formatting violations, CI 48117841209 / 48117841369 / 48117841092. Candidate source cleanup separates table data from number parsing, common whitespace and chapter sequence ownership, version notes, translation salvage, matching blocks and TXT marker candidates. No intentional behavioral changes; original comparative CI required.

- Candidate EPUB complexity cleanup: separate validated entry layout, OPF/NCX metadata, archive writer and replacement preparation/validation/write while preserving original order, metadata, atomic staging and input-handle ownership on Windows. Stacked on PR #33; no Python or dependency changes. Strict comparative and architecture CI pending.

- Candidate backup/source complexity cleanup: separate backup archive member verification, staged archive publish/cleanup, SQLite backup stepping and source binding/import validation plus single-row import. Preserve original SQL, transactions, error ordering, archive checks, staging and cleanup. Restore operations unchanged. Stacked on PR #34. Full original comparison and Repository rules pending.

- Architecture #33/#34 accepted (12 then 9 violations). #35 audit 48124732285 found four remaining complexity violations, with no new/worsened debt; full comparisons and backup parity passed. Pinned rustfmt correction applied. Restore decomposition candidate: preserve journal protocol, preflight allowlist and hashes, isolated stage, entire rollback-set validation before reverse-order rollback, after-replace callback, commit and startup marker checks. No change to exclusive ownership precondition or durability guarantees. Strict architecture and parity CI pending; no Python changes.

- Architecture #35 accepted; #36 initial audit 48125799774 measured 0 hard violations and 0 regressions, original comparison and M06 passed; pinned formatting corrected, rerun pending. M07 provider-core candidate uses immutable packaged provider/model cards, runtime discovery, Gemini REST request and typed HTTP failure metadata, session-owned sticky model failover; no live network calls, real credentials or paid requests. Persistent execution and scheduling remain open.

- Provider contracts #37: initial 93/93 original comparisons on Linux and Windows; zero hard architecture violations, exact rustfmt correction applied. Scheduler/key-pool candidate preserves session ownership, round-robin key leases, strict provider/key/model ceilings, role priorities/aging, RPM/RPS spacing, rolling TPM reservations, cancellation, cooldown and pre-provider refund. Explicit monotonic clock and pollable admissions for future executor integration. RPD persistence, adaptive global transport controller and HTTP/SSE remain separate.

- Candidate durable RPD ledger: same SQLite request_ledger schema and SHA-256 key identity, bounded eight-connection WAL pool, atomic BEGIN IMMEDIATE budget check + one start, original shared/per-model count window and prune behavior, idempotent legacy import. Compare to actual Python ledger and existing database fixtures; concurrent admission test across two independent instances. Reset-window computation/settings integration and real provider-start wiring remain open. No live data or API calls.

- #38 accepted: 35 original scenarios / 1228 operations each OS, zero architecture violations. #39 initial 14 scenarios / 672 operations and concurrent RPD admission passed; format corrected, rerun pending. Candidate session-wide adaptive network controller and quota window: shared pacing, inflight cap, rolling availability ratio, half-open single probe, typed transport vs provider errors, AIMD recovery, neutral non-availability outcomes, owner registry, original rolling/daily RPD start and exhaustion/next-reset policy. Pinned chrono/chrono-tz IANA backend for Windows and Linux; original Python current-offset replacement semantics retained. HTTP/SSE transport and real executor wiring still pending.

- #39 accepted: 14 scenarios / 672 operations on both OS, concurrent RPD admission and original SQLite interoperability passed. #40 candidate network and reset policy initially had zero hard violations; formatting and probe serialization corrected. Gemini response candidate decodes the original JSON-array streaming protocol (not SSE), incrementally handles UTF-8/JSON chunks, answer vs thought parts, STOP/partial/block, ordered in-stream provider 503 metadata, transport stalls and physical non-stream prefix salvage; records progress counters without exposing thought text. Original call_api response branches executed with synthetic byte chunks. No sockets/credentials or real quota consumed; production HTTP transport and executor integration remain pending.

- #40 accepted: 369/369 scenarios, 1544 operations each OS, zero architecture violations. #41 initial 98/98 response scenarios each OS, zero hard violations; formatting corrected. Candidate real Gemini async transport: reused client with native trust roots, explicit HTTP/SOCKS proxy, no redirect, environment proxy or hidden retries, total/read deadline, cancellation, typed HTTP/transport outcomes and bounded byte-level response processing. Explicit safety deviations: malformed enabled proxy fails closed rather than direct fallback; responses bounded to 64 MiB (error bodies 1 MiB); only observable transport milestones. Loopback HTTP unit tests, no live provider call, no actual credentials or quota; RPD/executor/auth-state wiring pending. Resolve and review Cargo.lock in branch-only bootstrap before normal locked CI.

- #42 merged at b0b8632b; locked CI 48144452682 (Linux/Windows core), 48144452672 (backup both OS), 48144452713 (repository rules) successful. Live provider/TLS/proxy still untested. Candidate application-layer executor: worker key lease, request envelope and role policy, preflight/scheduler/preflight/network/atomic RPD/transport, RAII cancellation, quota evidence and backoff. Actual SQLite and synthetic transport scenarios; full CI pending. [Acceptance](acceptance/M07-gemini-executor.md).

- #43 initial CI Linux core/backup PASS, Windows test harness FAIL (0xc0000409), architecture FAIL (9 hard violations, 4 formatting files). Candidate correction: acyclic types/session/executor decomposition and uniquely created Windows fixture directories with non-double-panic cleanup. Full rerun pending; no Python or limit changes.

- Candidate worker retry decision policy stacked on #43. Port original ErrorAnalyzer rules, history classification and limits, terminal/fresh recovery, chunking, noncountable transient retry and exhaustion/failover effects. Actual Python oracle comparison added to existing Linux/Windows CI. Durable queue transitions and persistent key status remain open. [Acceptance](acceptance/M07-worker-policy.md).

- #43 accepted and merged at a5f6a629: 5/5 CI jobs, strict architecture zero violations. #44 Linux original ErrorAnalyzer comparison 4960/4960, formatting corrected; Windows and final CI pending. Candidate session-wide sticky failover and worker effect boundary: actual model ID selected before admission, success reset and stale-failure guard, actual fallback card RPD bucket, auth vs quota and fatal configuration disposition. Persistent key status and durable queue effects remain pending. [Acceptance](acceptance/M07-worker-session.md).

- #44 merged d0c361f2 (9/9 jobs, 4960/4960 original ErrorAnalyzer cases on each OS); #45 initial functional CI passed on both OS, architecture zero hard violations, formatting corrected. Candidate persistent key settings: original JSON metadata and SQLite legacy import, atomic replacement, selected-key filtering and restart recovery, auth evidence, model-specific provider quota, manual reset without RPD rollback. Exact cross-process Python lock interoperability and old flat/non-UTF-8 migration pending. [Acceptance](acceptance/M07-key-settings.md).

- #46 initial Linux core and backup passed; strict audit found two wildcard imports and two fan-out regressions plus six formatting files. Split key eligibility into a leaf module, removed redundant network type import, replaced wildcards, applied pinned formatter output. Rerun pending; no budget changes.

- #46 candidate corrections reduced architecture debt from 4 to 0; final formatter import corrected. Candidate M07 queue core: original in-memory SQLite tables, owned claim/retry/complete/fail and rescue, history, atomic snapshot and staged restore, Python snapshot interoperability. File signature calculation, debounce, debt scheduler and full task manager remain open. [Acceptance](acceptance/M07-queue-core.md).

- #46 merged 0f10f3e5 (5/5 jobs). #47 initial Linux core and backup passed; Windows failed snapshot flush (OS error 5), architecture zero debt with three formatting findings. Candidate fix opens a writable handle for file sync, covers existing snapshot replacement and applies exact formatter output. Both OS rerun required.

- Candidate #47 Windows snapshot flush uses writable file handle; final CI pending. Candidate queue planning/checkpoint: Python bounded EPUB identity (pinned md5), initial single/batch deduplication and inherited error history, commit revision, one 750 ms checkpoint owner, explicit flush/final barrier, 40 original Python comparison combinations per OS. Debt and manager integration remain pending. [Acceptance](acceptance/M07-queue-planning.md).

- #48 functional cross-platform CI 80/80 planning comparisons and 8/9 jobs, zero architecture debt; two formatting files corrected. Candidate M07 debt queue: held parent/checkpoint + scoped repair rows, same-kind pack claim, neutral release, scope-checked completion, bounded retries and one materialized context expansion, local-finalize requeue and durable result reads. Original Python stateful comparison added. RPD safety-flush and worker orchestration pending. [Acceptance](acceptance/M07-debt-queue.md).

- #48 accepted and merged at 5d70753d (9/9 jobs, 40/40 queue-planning each OS); #49 initial 25/25 original DebtOperations transitions each OS, zero architecture debt; five formatting findings corrected. Candidate M07 recovery policy: coherent cached SQL summary, primary/executable flags, original bounded safety and final drain, atomic single fresh retry. Manager invocation, pack processing and local finalization remain pending. [Acceptance](acceptance/M07-recovery-policy.md).

- #49 merged 9ee79254 (9/9 jobs, 25/25 original debt transitions on both OS); #50 initial Linux 580/580 recovery policy operations, zero architecture debt; eight formatting findings corrected. Candidate M07 debt wire: reuse #21 pack/split, exact original prompt, independent response salvage/coverage, DOM, echo and cross-item guards, alignment fingerprint and per-kind repair runway. Actual dispatch and chapter finalization remain pending. [Acceptance](acceptance/M07-debt-wire.md).

- #50 accepted and merged f804a870 (9/9 jobs). #51 initial CI compile failure from serde derive not enabled, zero hard architecture debt; explicit ordered serializer and formatter corrections committed. Candidate M07 debt dispatch connects real owned debt queue, existing source pack/parse and session executor; deterministic pre-provider splitting, independent partial commit, counted/neutral release, MAX_TOKENS budget feedback and cancellation cleanup. Actual worker orchestration, context builder and local finalization remain pending. [Acceptance](acceptance/M07-debt-dispatch.md).

- #51 merged ce031311 (9/9 jobs, 279/279 original debt-wire comparisons each OS); #52 initial 8/9 functional jobs, one fan-out violation and six formatter findings; corrected in f77bca1b. Candidate M07 local EPUB coverage-v2 finalization: coherent owned debt snapshot, durable scope recheck, actual original chapter read, local DOM/QC/provenance reuse and immutable review staging. No project registration or completed marker until original quality-store and map persistence is connected. [Acceptance](acceptance/M07-local-finalization.md).

- #53 initial architecture scan 173 files, zero hard debt, six formatter findings corrected at be0e2483. Candidate M07 quality store: original current project-local schema (11 tables/15 indexes), immutable source document and unit registration, atomic revision/provenance, many-to-many and legacy projection, quality state and finding lifecycle, direct Python SQLite comparison. Historical schema migration, original map/XHTML commit and quality integration remain pending. [Acceptance](acceptance/M07-quality-store.md).

- #54 initial 38/38 quality store comparisons on both OS, 8/9 jobs and zero hard architecture debt; eight formatter files corrected at 35b66638. Candidate original EPUB project publication: bind canonical source IDs, deterministic revision and XHTML, translation_map.json, owned queue completion after all stages. Offline only; explicit overwrite, relative path, cross-resource crash reconciliation and semantic audit remain open. [Acceptance](acceptance/M07-epub-project-publication.md).

- #55 initial 8/9 functional jobs, complexity 22/21 with limit 20 and four formatter findings; refactor at 43a5d7f6 passes Repository rules. Candidate M07 single EPUB primary: original unit prompt, canonical source preflight, admitted executor, paid-coverage checkpoint, simple disjoint repair scopes and local-only project registration. Full original structural/completeness/window and residual planner, manager and crash reconciliation remain pending. [Acceptance](acceptance/M07-primary-epub.md).

- #56 initial functional CI 8/9, four architecture findings corrected by leaf scope/wire/fixture split, re-audit 196 files zero hard debt, two remaining formatter corrections at 8eff7282. Candidate M07 original coverage debt detection, bounded phase-shift and completeness windows, residual owned checkpoint and new repair rows with prior evidence retained. [Acceptance](acceptance/M07-coverage-debt-planner.md).

- #56 accepted 9/9 jobs and merged 89b200a2. #57 initial compile failure isolated to test JSON macro; formatter and macro corrected at 1329e9e6, Repository rules and Linux core pass; Windows rerun pending. Candidate M07 proactive DOM split and split-v2 offline plan: exact unit and ratio selection, tag-path merge, canonical disjoint leaf scope, immutable complete leaf checkpoint and reconstruction. Deferred leaves and actual worker/queue and parent publication remain open. [Acceptance](acceptance/M07-split-v2-planner.md).

- #57 accepted 9/9 with 291/291 debt-wire scenarios per OS; merged 58bf503c. #58 initial 8/9 functional success and zero hard debt, formatter fixed at 4be5e128. Candidate M07 split-v2 step executor: owned plan/paid/complete/deferred leaves, atomic debt handoff, snapshot reopen and original project publication from reconstructed global provenance. Sequential leaf settlement is a documented deviation; manager and emergency chunk path remain open. [Acceptance](acceptance/M07-split-v2-executor.md).

- #59 initial 8/9 functional success and zero hard architecture debt; 12 formatter files fixed at 879382c6. Candidate M07 EmergencyTask + ChunkAssembler: original raw split/body extraction, atomic priority child creation and parent failure, exact generation/source assembly, original revision/map commit before cleanup. Independent emergency chunk provider worker still pending. [Acceptance](acceptance/M07-emergency-chunks.md).

- #61 initial 8/9 functional jobs, 221 Rust files zero hard debt; nine formatter files fixed at 6e3914bf. Candidate M07 independent emergency chunk worker: source-bound paid coverage, shared primary response decode, atomic deferred repair or chunk_results completion, exact original assembly. Nested split and old legacy partials remain pending. [Acceptance](acceptance/M07-emergency-chunk-worker.md).

- #62 functional CI 8/9, architecture complexity 23 and test length 158; split helpers and merged main at 26f84e8b, Repository rules pass. Candidate M07 original HTML EPUB batch prompt/boundary protocol and atomic exact success/failure partition; paid raw response checkpoint, no publication until per-chapter validation is ported. [Acceptance](acceptance/M07-epub-batch-protocol.md).

- #63 merged at a7f7ce96; 9/9 jobs, 234 Rust files, zero hard debt or formatter findings. Candidate admitted batch attempt: original HTML prompt, streaming allowance, paid raw response and attempt metadata, exact source hash revalidation and local candidate extraction after snapshot reopen. No chapter acceptance/publication or live calls. [Acceptance](acceptance/M07-epub-batch-executor.md).

- #64 initial Linux/Windows core and backup passed; two cyclic dependency edges and four formatting findings corrected at 393eb746, final CI pending. Candidate M07 HTML batch completeness: original deterministic marker repair and length/meaningfulness, per-chapter local assessment with exact media map, 28 additional Python comparisons per OS. No acceptance or publication. [Acceptance](acceptance/M07-epub-batch-completeness.md).

- #64 merged at fb5cf1f2 (5/5 jobs); #65 initial functional CI 8/9, batch protocol 73/73 on each OS, zero hard debt, four formatter findings corrected at 4a617f1e. Candidate original non-entity lexical gates and CJK advisory, 130 additional original comparisons per OS. Entity gates and actual chapter context binding remain open. [Acceptance](acceptance/M07-epub-batch-lexical-qa.md).

- #65 merged at b729d0e6 (9/9 jobs, 73/73 original batch comparisons per OS). #67 initial Linux batch comparison 203/203; fan-out and formatting corrected at fe807230. Candidate entity QA adds 24 direct Python cases per OS for substitutions, aliases, single-CJK ambiguity and coreference. [Acceptance](acceptance/M07-epub-batch-entity-qa.md).

- #67 merged at d3355cc6 (9/9 jobs); #68 initial 8/9 jobs, 227/227 batch comparisons on each OS, zero hard debt, formatter corrected at 00a38574. Candidate scoped batch prompt and local terminology QA with actual versioned glossary compiler and per-chapter matcher, six additional Python comparisons per OS and real EPUB recovery test. No completion or publication. [Acceptance](acceptance/M07-epub-batch-scoped-qa.md).

- #68 merged at 43ff7dc6 (9/9 jobs, 227/227 original batch comparisons per OS). #69 initial 8/9 jobs and 233/233 per OS; test fan-out and three formatter findings corrected at d424dfae. Candidate structural validator and full marked XHTML assembly: 26 additional original comparisons per OS, no new locked packages or Python edits. Registration remains pending. [Acceptance](acceptance/M07-epub-batch-structure.md).

- #69 merged at f9ee29e1 (9/9 jobs, 233/233 original batch comparisons per OS). #70 initial 8/9 jobs, 259/259 per OS, zero hard debt, formatter corrected at bbc838ab. Candidate canonical source-unit provenance, final XHTML and local paid-batch registration/partition with retained paid response on storage error; 12 additional original provenance comparisons per OS. [Acceptance](acceptance/M07-epub-batch-registration.md).

- #70 merged at dd1cf491 (9/9 jobs); #71 initial Linux 271/271 original batch comparisons, registration/recovery test passed, zero hard debt, formatter corrected at 07afbfed. Candidate original semantic auditor payload, evidence demotion and findings/status persistence, with direct Python and real SQLite comparisons. Provider wiring and semantic repair remain pending. [Acceptance](acceptance/M07-semantic-audit-contract.md).

- #71 merged at 67212638 (9/9 jobs); #72 initial 8/9 functional success, claim complexity 25 and five formatter findings corrected at 564a09cc. Candidate revision-bound semantic executor: original non-stream 4096-token role with quota reserve; owned canonical SQLite snapshot, fail-closed partial/invalid audit, atomic snapshot-checked findings/status persistence and recorded transport tests. Caller retains report; durable journal, manager and targeted repair remain pending. [Acceptance](acceptance/M07-semantic-audit-executor.md).

- #72 merged at de8f748b (9/9 jobs); #73 initial functional CI 4/5, zero hard debt, formatter corrected at f6511e9e. Candidate original targeted repair plan, strict replacement/verification protocol, safe scoped DOM edits, updated provenance and scoped audit result filter. 75 additional original comparisons per OS plus two local tests. Executor and durable repair candidates remain pending. [Acceptance](acceptance/M07-targeted-repair-contract.md).

- #73 merged at 9b06c426 (two repeated CI cycles, 10/10 jobs); #74 initial functional 8/9, zero hard debt, formatter and comparison count corrected at 097c5ccf. Candidate admitted targeted repair/verify executor and existing SQLite repair_candidates persistence: stage before verify, rebuild after reopen, keep failed verification pending, durable resolved proof avoids repeated verify. No final revision/file promotion. Three recorded-transport/SQLite tests. [Acceptance](acceptance/M07-targeted-repair-executor.md).

- #74 merged at 354ceeb9 (9/9 jobs); #75 initial 4/5 functional pass, module cycle and six formatter findings corrected at 37d574dc. Candidate verified repair promotion: atomic revision/provenance/findings/lineage/candidate settlement and guarded local XHTML replacement, recoverable DB/file gap, no remote publication. Two real EPUB/SQLite tests. [Acceptance](acceptance/M07-verified-repair-promotion.md).

- #75 merged at d9029047 (5/5 jobs); #76 initial Linux success, three complexity and one fan-out violation refactored and formatter applied at 7f7fcf1b, synced to accepted main at aac8cb37. Candidate session-scoped repair_verify_task scheduling and ownership-guarded verdict/promotion/terminal completion. One new real SQLite/recorded provider queue integration test. [Acceptance](acceptance/M07-worker-repair-continuation.md).

- #76 merged at 8f5369e4 (5/5 jobs); #77 initial 4/5 functional pass, root queue fan-out and four formatter findings corrected at 75dc4cd2. Candidate original eight-type factory and retry stream strategy, owned one-step dispatch for existing four EPUB/repair task types, direct paid-batch settlement and stale owner gate. 81 additional original router/factory comparisons per OS and one actual EPUB/queue dispatcher test. Session lifecycle remains pending. [Acceptance](acceptance/M07-worker-task-dispatch.md).

- #77 merged at d15cab04 (5/5 jobs); #78 initial Linux pass, two fan-out and four formatting findings corrected at b44d844e. Candidate original worker failure decisions applied through coherent ownership/history CAS, atomic retry/failure/fresh/emergency/abort settlement, single managed claim and one-step dispatcher wrapper. Three offline queue/session tests. [Acceptance](acceptance/M07-worker-owned-failure-settlement.md).

- #78 merged at 73b7e8de (9/9 jobs), #79 merged at d75f79a1 (5/5 jobs); #80 integrated manager passed six Linux runtime scenarios, final fan-out/formatter fixes at 56b1b047 under recheck. Candidate post-registration semantic QA, same-session revision deduplication and outcome report, exact mapped file/source guards, scoped canonical authority, 15 direct authority comparisons per OS, two recorded-transport/real EPUB tests. [Acceptance](acceptance/M07-project-semantic-audit.md).
