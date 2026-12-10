# M07 — project-session repair verification continuation

Frozen Python: 1d137e2da8e8ede685e4194e6a45670ecd29a3a5.
Original engine/session.py _enqueue_pending_repair_verifications and
taskers/repair_verify_processor.py.

Project-wide pending repair IDs schedule priority repair_verify_task
payloads with one-request cost. Stable session-scoped IDs prevent
same-session duplicate scheduling; active tasks also deduplicate after
queue snapshot restore. A fresh session can revisit a deferred candidate.
Owned queue snapshot checks protect local verdict persistence, terminal
completion and local revision/file promotion. Noncountable transient
provider failures requeue; nontransient incomplete/uncertain verification
finishes this session's service task, leaving durable pending candidate.
Resolved proof and accepted crash replay skip the provider; complete
only after successful local file write. No generation or translation in
the continuation task.

One recorded-transport/real SQLite and queue integration test covers
priority, duplicate scheduling, rescue/stale worker rejection, pending
verdict and next-session scheduling. Existing original contract tests
retained. No schema, new dependencies or frozen Python edits.

Limitations: explicit single-project queue binding and session ID;
manager must call scheduler, persist snapshots, pace retry, enforce
worker lifecycle and retain a returned paid report if local persistence
fails. Convenience process_repair_task currently returns Storage on a
commit error; caller needing in-memory paid-reply retry can use the lower
level VerifyReport::persist_owned. No durable paid-reply journal before
SQLite commit. Accepted candidate replay requires an existing queue
task/explicit local repair invocation; no scan of every accepted record.
No cross-resource atomic commit or external publication. This is the
first service-task dispatcher, not a complete manager. CI pending.
