# M07 — bounded worker runtime and terminal session barrier

Frozen reference: 1d137e2da8e8ede685e4194e6a45670ecd29a3a5.
Original engine/session.py, engine/workers.py and engine/lifecycle.py.
Independent package on accepted main; no dependency on the pending worker
dispatcher/failure-settlement packages.

A single-use runtime owns its Session and Queue. Bound workers by configured
instances and exclusive usable key leases, ramp up one per interval, use unique
session-generation worker IDs, replace retired/exhausted keys only after join.
Drain disallows new claims/requests while allowing the active transport to
finish; explicit cancel additionally interrupts transport. The injected worker
driver owns serial processor/debt execution and must honor these signals.
Rescue claims/debts after normal exit, panic or cancellation before terminal
snapshot. A task guard also attempts rescue during future unwind/drop. No
normal terminal outcome until all active worker futures have joined.

Save an initial and periodic changed queue snapshot, and a final snapshot
after drain; fresh refuses existing files, explicit resume validates original
EPUB signature and rescues active rows. Preserve the legacy snapshot envelope.
Separate execution status from unresolved work, failed tasks, retained chunks
and pending repair candidates. Schedule project pending repairs at start and
when the queue drains, respecting same-session deduplication. No credentials in
worker IDs or report. No new dependencies, database schema or Python edits.

Four offline runtime tests exercise actual queue/key leases, bounded parallel
worker slots, snapshot resume, graceful drain, key rotation and panic rescue.
These use a synthetic driver and source identity, not live API or real EPUB
translation. CI pending.

Limitations/deviations: runtime requires explicit driver and unique session ID;
the concrete worker dispatcher, deferred debt admission, audit/repair pipeline,
terminal chunk assembly, full quality report and automatic key replenishment
are not connected by this package. A driver must return Blocked rather than
spin when no progress is possible. No detached daemon tasks or forced normal
shutdown before join; callers must request stop and await completion. Snapshot
interval creates a crash gap until the next successful save; per-paid-attempt
durable journal remains open. Single runtime must exclusively own its snapshot
and project; concurrent external/Python writers are not supported. The legacy
EPUB signature is bounded, not full cryptographic source verification. Local
storage errors stop the runtime; failed final snapshot is not reported as
successful completion. No deployment or remote publication.


## Integrated project dispatcher (same PR, now stacked on accepted worker policy)

Synchronize the exact tested #79 tree after #78 squash merge. Connect
SessionRuntime::run_project to concrete worker claims, current task scopes,
versioned prompts, deterministic batch/emergency IDs and the admitted
dispatcher. Re-run only paid/checkpoint steps that actually change owned
payload; stop explicitly on unsupported or no-progress work. Use bounded
noncountable retry delay/limit and original worker policy; fresh retry
preflight checks actual selected model's remaining RPD. Explicit split
target (not an inferred Python default). Add final debt drain with a
fallible pack-scoped context builder, retaining the existing public debt
API. On terminal worker barrier assemble ready local fragments and then
save the queue, preserving other incomplete fragments. Explicit local-only
resume allows supported paid checkpoints without provider starts; split
checkpoints and pending verification needing a request are blocked.

Two additional real EPUB/SQLite tests exercise full retained batch local
registration and local-only fresh work preservation. Four prior runtime
tests retained. Total six integration tests. No live calls, frozen Python
changes or new dependencies. Loopback-only test proxy and local-only gate.
Intermediate recovery safety-pack budgeting, automatic semantic audit after
each registration, persistent key replenishment, unported glossary/context/
raw/hello processors, and pre-snapshot paid-reply journal remain open.
Fresh retry preflight confirms at least one request rather than whole
session runway; original terminal policy still decides when retry is legal.
Explicit caller-owned project context remains immutable during this run.
No full Python engine parity or remote publication claim. CI pending.
