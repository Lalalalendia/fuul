# M07 — owned worker failure policy and single-claim lifecycle

Frozen Python: 1d137e2da8e8ede685e4194e6a45670ecd29a3a5.
Original UniversalWorker._process_single_task_with_retries,
_handle_task_result, ErrorAnalyzer and EmergencyTask transition.

Read exact owned payload/debts and counted history under one queue read.
Commit counted history and selected queue transition in one transaction
(CAS on owned snapshot and history). Countable retries have priority;
noncountable retries use ordinary front unless a recovery checkpoint
exists. Terminal failure, fresh retry and emergency split use existing
validated storage boundaries. Fresh denial fails closed; active debt
prevents terminal abandonment. Emergency child inheritance includes
the current counted error and rolls back together with parent on failure.
Abort rescues task and active debt before the manager releases key lease.
Apply key/model/session effects only after queue CAS; stale worker cannot
exhaust key or mutate history. A manager serializes each worker generation;
new primary claim rejects an existing active task/debt.

Public one-step wrapper joins dispatch and original failure decisions for
provider stops and residual failed batches (network partial retains
network classification; other partial batch failures count as validation).
Cancellation/drain rescues worker; local configuration/storage/admission
errors stop explicitly instead of pretending to be provider errors.
The original partial-text presence test retains a boolean only, not text.
Three offline tests of real queue/session: counted/noncounted sequence,
stale worker and quota shutdown, arbitrary checkpoint rejection.
Existing original policy and dispatcher parity tests remain required.

Differences: immediate rescue on abort rather than leave in_progress until
worker shutdown, strict single-owner claim and exact checkpoint CAS.
Queue and model/key persistence are separate resources; if session effects
fail after queue commit, stop worker rather than repeat a counted decision.
The manager supplies emergency IDs, fresh retry runway, warning count and
unique worker generation, serializes steps, persists snapshots and owns
backoff/parallel lifecycle. No automatic arbitrary exception checkpoint
installation or live requests. No schema, new dependencies or frozen
Python edits. CI pending.
