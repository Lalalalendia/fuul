# M07 deferred recovery scheduling candidate

Depends on #49. #48 merged at 5d70753d (9/9 jobs). Preserve original session-local
policy: disabled legacy, idle, primary work deferred, one safety owner with
high/low water 240/60, interval 75 chapters, age 1800s, ratio 0.15 and maximum
12 packs by default; final drain parallel after primary work and managed
producer cease. A safety pack budget is not a reservation or guarantee of RPD:
actual starts still pass the executor ledger. Count progress without recovery
parent/chunk double counting. Count only safety packs attributed to the owner.
Owner release after worker rescue is a new explicit manager hook; retain used
budget rather than restart the window. Configuration expects typed JSON, not
arbitrary Python truthy or string coercions.

Aggregate original debt summary and executable/primary flags under one queue
lock, cache by committed queue revision (more conservative than Python's
separate debt/work revisions). Managed producer is supplied by the manager.
Fresh EPUB retry clears terminal debts and requeues with fresh_retry_used and
preserved metadata/history in a single transaction; requires current owner,
deferred finalize-only checkpoint, approved budget and no active debt.
No full retry after the marker. This strengthens the original separate
clear/requeue calls. The actual manager must still invoke these boundaries,
count claimed packs at the original worker boundary, use real quota runway,
and connect local finalization and chapter persistence. No real API calls.

Three Rust tests and stateful Python RecoveryOperations comparison, with
event/lock/clock boundaries isolated and localized announcement presence
normalized. Existing parity gates remain. CI pending.
