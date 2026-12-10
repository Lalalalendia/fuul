# M07 — original task factory and worker stream strategy

Frozen Python: 1d137e2da8e8ede685e4194e6a45670ecd29a3a5.
Original core/workers.py UniversalWorker._execute_task and
core/worker_helpers/task_factory.py.

Port all eight original processor identities and exact stream-mode
alternation from durable counted failure history. Large tasks
(epub/glossary/chapter context) switch after two errors and every two
errors thereafter; the others alternate after each error. Keep original
strategy logging flag. The repair verifier itself remains forced
non-stream by its own original protocol.

One public dispatch step reads current owned payload/history, rejects
wrong EPUB/stale owner and routes existing single, saved/new split,
batch, emergency chunk and repair verification processors. Fresh batch
requests save response; the next step settles the exact paid checkpoint
using the current project context and explicit ordered child IDs. No
hidden provider retries. Unsupported known processors are reported as
PROCESSOR_NOT_PORTED without spending quota or marking tasks complete;
unknown task types fail closed.

81 direct original Python router/factory comparisons per OS (eight
types plus unknown, nine failure counts), executed with recorded
processors, alongside existing error policy comparisons. One actual
EPUB/queue local paid batch dispatcher integration test: stale owner,
partial registration, residual task and no provider charge.

Explicit manager input for project/context, fresh split selection and
ordered batch IDs. The caller must serialize steps per unique worker
generation, handle returned stop/deferred/unsupported states, persist
queue snapshots and settle failure policy. Actual lifecycle, automated
post-translation audit scheduling, debt admission and emergency assembly
orchestration remain open. No new dependencies, original Python edits
or live API calls. CI pending.
