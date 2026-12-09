# M07 session failover and worker effect candidate

Depends on #44; #43 is merged at a5f6a629. The accepted provider failover
algorithm can now validate fallback against the actual session's model cards,
including discovered cards, instead of a separate packaged catalog.
The session lazily initializes one mutex-protected active model. Before any
request envelope, scheduler or RPD admission, choose that effective model.
Return its ID alongside the transport result. Only a complete successful
provider response resets the streak for the current model. A worker-level
PROVIDER_UNAVAILABLE decision advances the streak exactly at the original
ErrorAnalyzer boundary, not for internal retries. Stale failures never affect
the new fallback. No automatic repeat, no key penalty for provider outages.

At the worker failure boundary, apply in-memory key exhaustion for explicit
authentication rejection or provider/local quota exhaustion, distinguish
these outcomes for persistence, and return the original manager's drain or
cancel-session command. Configuration/model/location failures do not rotate
keys. No raw exception message is retained in failover state.

The worker owner still has to call this boundary once, persist queue and
failure history, apply cancellation/drain commands, handle temporary key
rotation, persist authentication/exhaustion statuses and restore them at
startup. No new persistent settings format introduced here. Tests exercise
shared sticky state across two keys and the actual fallback SQLite RPD bucket,
plus distinct key/session effects. Existing Python parity tests remain
mandatory. No live provider calls, full CI pending.
