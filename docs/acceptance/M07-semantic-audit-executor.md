# M07 — revision-bound admitted semantic audit

Frozen Python: 1d137e2da8e8ede685e4194e6a45670ecd29a3a5.
Original semantic_auditor.run_semantic_audit, run_semantic_audit_if_enabled
and persist_semantic_audit.

Separate explicit audit role through the admitted Gemini executor. Preserve
non-stream, allow_incomplete=false, no translation system instruction, 4096
output tokens, actual effective model metadata and existing three-remaining
RPD reserve (one charge). Disabled flag performs no call. Never salvage
partial audit JSON as a successful audit. Malformed JSON and provider failures
produce audit_unavailable. Cancellation, quota/admission/configuration stop
decisions propagate to the manager, not accepted audit results.

A QualityStore snapshot owns the exact revision row, source units and
provenance under one read transaction. Use registered canonical unit IDs
rather than regenerated identities. Do not retain SQLite locks across
provider I/O. AuditReport is retained by its caller and can retry local
persistence without another provider call. Compare snapshot under immediate
transaction before committing findings and quality state together. Reject
stale state/graph. Existing direct persistence now also commits findings and
status atomically; same observable normal-path Python status rules.

Three offline tests exercise actual project SQLite, actual ledger/admission,
recorded transport response, exact source evidence, one charge, disabled and
reserve behavior, partial/malformed response, stale state and persisted status.
Existing original audit and SQLite comparisons remain required.

Differences: explicit prepare/execute/persist stages; an in-memory report is
not a durable paid-response journal (restart recovery of audit response remains
open). The caller supplies compiled authority and may choose an independent
auditor Session; sticky model state inside a session is preserved. Provider
failure diagnostics use sanitized Rust error categories. Cross-process same-
revision concurrent audits with unchanged snapshot require manager ownership.
No automatic targeted repair, automatic scheduling, live API calls, remote
publication, new dependencies or frozen Python edits. CI pending.
