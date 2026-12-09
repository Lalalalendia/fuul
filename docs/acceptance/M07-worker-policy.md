# M07 Worker retry and recovery policy candidate

Depends on #43, no additional external dependency or architecture budget change.
Port the decisions of immutable Python ErrorAnalyzer and _fresh_retry_used:
separate recorded error and returned classification, per-type and aggregate
attempt ceilings, terminal validation recovery, optional chunk fallback,
noncountable network/provider errors, model failover trigger, request-budget
worker exhaustion, and one fresh retry only for eligible deferred finalization
with runway. Return effect intentions rather than executing any hidden retry.
The caller must validate and persist the checkpoint, update failure history
and queue state atomically before further provider calls; those write paths,
persistent auth status and connecting session failover are not accepted here.

The comparison executes the original Python classes/methods, not a rewritten
oracle, with isolated task history/event/key/scheduler side-effect fixtures.
Cross product: 31 error variants, 8 payloads, 5 histories, chunk flag and
fresh-budget flag: 4960 cases per OS. No real API calls. CI results pending.
