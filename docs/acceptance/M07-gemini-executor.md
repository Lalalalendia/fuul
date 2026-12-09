# M07 Gemini executor candidate

Connect the accepted provider transport to the actual SQLite RPD ledger and
session-scoped scheduler/network controller in a new application-layer crate.
Python reference: src/full_cycle_app/translation/gemini/api/base.py
(`_validate_request_envelope`, `_preflight_request_budget`, request admission,
`_consume_request_budget_atomically`, health/cooldown and temperature helpers).
Original source is unchanged.

Worker-owned key lease; no per-attempt hidden key rotation or retry. Model card
selected from the session catalog. Validate the conservative request envelope
and transport configuration, check RPD before and after the scheduler, acquire
the network slot, check cancellation/drain, then atomically consume one RPD
start. Semantic audit needs 3 remaining slots; targeted repair needs 2; only
one is consumed. SQLite errors fail closed. No refund after a committed start,
even if cancellation or task destruction races the actual HTTP send. Before
commit, RAII refunds scheduler reservations and cancels/finishes network
admissions; guards live inside the blocking commit task to avoid a detached
commit after refund. No mutex is held over an async wait. SQLite operations
run in blocking tasks. Return actual transport outcome, partial text, HTTP
authentication evidence and remaining RPD; caller owns chapter persistence,
persistent authentication/key status, worker retries and model failover.
Graceful drain blocks new starts but does not interrupt an admitted send.

The new application crate depends on providers and storage as already allowed
by the application layer; no new external crates or architectural limit
changes. Existing locked dependencies are unchanged. Jitter uses wall clock
fraction, not Python's random generator; its bounded +/-15% contract remains.
The typed attempt boundary tests use actual isolated SQLite, scheduler and
network guards and synthetic outcomes, no live provider calls. Existing
transport loopback tests and Python comparisons remain mandatory. Full
executor-versus-Python comparison, integrated real TLS/proxy, full settings
overrides, worker error counters/rotation, sticky failover and chapter queue
execution remain open. No production acceptance or external calls claimed.

Initial PR CI: Linux core and backup policy passed; Windows failed with
test harness exit 0xc0000409, with preceding failed fixtures but no assertion
detail. Architecture audit found 7 cycle edges, fan-out 9 and complexity 21,
plus formatting drift in 4 files. Split leaf contracts, session ownership and
executor; separate admission from commit and outcome. Unique test directories
use an atomic process-local counter plus exclusive creation; report cleanup
failure without double panic during unwinding. Timestamp collision is a
suspected Windows cause, not yet proven. Rerun both OS and architecture before
acceptance. No gates relaxed.
