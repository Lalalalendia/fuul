# M07 — project quality continuation and scoped repair generation

Frozen baseline: 1d137e2da8e8ede685e4194e6a45670ecd29a3a5.
Existing original semantic audit, targeted repair, pending candidate
verification and project quality store contracts are reused.

Optional explicit continue_audits and targeted_repair_enabled flags.
Read lightweight existing quality states for the chosen suffix/provider;
ignore superseded historical revisions, absent stable provenance and
revisions with an existing repair candidate. Recheck exact mapped XHTML
and original EPUB before the paid request and before local persistence.
Do not place new quality-only task types in the legacy queue snapshot.
Use a bounded session-local service backlog with one attempt per revision
and kind; reload the durable eligible states on the next session. Allow
service-only worker launch even if the primary queue is empty, with the
same lease, reserve, drain/cancel and terminal barrier.

On successful resumed audit, resolve only the obsolete infrastructure
SEMANTIC_AUDIT_UNAVAILABLE warning inside the existing revision CAS;
preserve all semantic findings and historical rows. This deliberately
differs from Python's additive unresolved warning behavior on re-audit.
New rejected/review_required audit outcomes schedule targeted repair if
enabled. Existing scoped evidence/repair planner decides eligibility.
Generation uses the two-request reserve and saves only a candidate, not
the mapped translation. The existing independent verification task is
scheduled at queue drain if configured. No repeated generation for an
existing candidate. No automatic replay after a rejected candidate.

Three offline tests: service-only manager and reserve denial; recorded
successful re-audit resolves only the infrastructure warning; recorded
targeted generation, no file change, durable candidate and deduplication.
Existing local-only and audit tests retained. No schema, new dependencies,
Python edits, real provider starts or external publication.

Limitations/deviations: session-local service queue is reconstructed from
durable quality statuses; paid-response journal is still missing, so a
crash after provider start but before local commit may require a new paid
request. Scope excludes old or unaligned revisions and emergency
assembly without stable provenance. Existing terminal candidate requires
explicit operator decision before another generation; no infinite retry.
Legacy Python did not automatically retry every eligible saved audit at
session tail; continuation is opt-in. Pending verification still requires
continue_repairs. Current manager does not use a distinct auditor pool.
CI pending; owner review required for retry-warning resolution and opt-in
service scheduling behavior.
