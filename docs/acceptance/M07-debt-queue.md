# M07 deferred translation debt queue candidate

Depends on #48. Port original DebtOperations defer, same-kind claim, release,
completion, terminal and completed results. Parent checkpoint and debt rows
commit atomically; parent held until all jobs are terminal; then requeued
with finalize-only checkpoint, not a new provider translation. Prioritize
smallest unresolved parent, bound same-kind packs by count/characters
(first oversize job admitted), serialize alignment feedback. Worker ownership
checked on every result/release. Stable SHA-256 over original canonical scope
(parent/job/chapter/atoms/source hashes), never mutable context. Wrong scope
fails terminally. One exact materialized-neighbor expansion on context echo
for missing/alignment, recompute hash and source cost; no guessed neighbors.
Three counted failures, same alignment rejection fingerprint, contamination
and expanded-window terminal rules. Noncountable network/cancel/RPD releases
do not spend repair attempts.

Caller supplies stable IDs and string atom/source arrays (malformed legacy
arrays fail closed instead of Python str coercion). Existing serialized JSON
layout may differ but fields/hash match valid original inputs. Same worker ID
must not be reused across stale ownership generations (existing queue rule).
Actual final chapter pipeline must honor finalize_only. Clear-terminal and
single fresh-retry atomic integration, aggregate debt summary/cache and RPD
safety-flush policy, task orchestration, glossary phases still pending.
No external dependencies or live API calls. Three Rust integration tests and
stateful direct Python comparison using original selected methods/functions
with isolated event/clock/connection boundaries. Locked CI pending.
