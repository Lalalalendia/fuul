# M07 — evidence-backed two-phase glossary queue

Frozen Python: 1d137e2da8e8ede685e4194e6a45670ecd29a3a5.
Original GlossaryBatchProcessor and core/queue/glossary.py.

Capture exact EPUB chapters, extract separate visible source documents;
preserve full response order and salvage only fully decoded top-level
JSON entries. Reject network-partial replies. Reuse existing original
discovery/canonization validators, source-key normalization, supplement /
update / accumulate partition rules. Store discovery rows and task
completion in one owned transaction. No canonical output is accepted
unless its key passed discovery.

Wait for all discovery tasks to be terminal (pending, in-progress and held
block the barrier). Merge in original sequence/candidate order, retain
earliest evidence and up to two different contexts, prefer other chapters.
Create bounded canonization batches once and keep original legacy payload
and tables. Explicit manager sweep closes the barrier after a failed last
task or snapshot restore. Canonization result/history and completion
commit atomically; same task cannot be completed twice. Raw accumulate
history and first/last-write clean glossary read supported. No schema or
dependency changes.

24 additional direct comparisons per OS: 14 reply cases, four source
document cases and six evidence merges, against actual Python methods.
Two real EPUB/SQLite tests cover parallel discovery order, partial reply,
snapshot restore, global dedup, hallucinated key rejection, stale owner
and network-partial rejection. CI pending.

Differences/limits: deterministic task IDs instead of UUIDs; stable
timestamp tie-breaker in read output. Strict duplicate chapter rejection
and current exact source check; conservative serde JSON prefix decoding
may reject malformed primitive tails that Python raw_decode accepts.
Representative well-formed XHTML body comparisons, not complete malformed
HTML parser equivalence. No automatic history deletion. Paid executor,
filtered canonization prompt context integration, legacy one-pass task
path, manager phase sweep and final project glossary export remain open.
This package exposes storage and pure contracts only, no real provider
requests, publication, or frozen Python edits.
