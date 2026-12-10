# M07 — admitted targeted generation and durable scoped verification

Frozen Python: 1d137e2da8e8ede685e4194e6a45670ecd29a3a5.
Original targeted_repair.run_targeted_repair_if_needed,
run_scoped_repair_verification, build_pending_candidate_verification_context,
quality_store.record_pending_repair_candidate.

Use current unresolved findings and stable canonical revision provenance.
Execute the original non-stream, no-system, 4096-token targeted_repair and
2048-token repair_verify roles with existing quota reserves (2 and 1).
No partial JSON salvage. A disabled repair does not spend quota.
Local generation rejects no-op, foreign/overlapping changes, deterministic
terminology failure and final publication-gate contamination. Stage the
candidate and repair_pending_verify status atomically in existing Python
repair_candidates table, before the verify call. Do not modify the original
revision or output file. Reconstruct the scope from saved candidate and
current draft after reopen; confirm exact findings, source IDs, target slots,
candidate hash, content and provenance. On verify failure keep pending;
negative verdict rejects candidate and restores quality status from unresolved
findings. All-resolved verdict is persisted, prevents repeat verifier calls,
and awaits a separate safe promotion step. No claim of final acceptance.

Three offline tests using real SQLite project/ledger and recorded transport:
generation and durable reopen, partial verification then resolved/reopen
without another API request, original quota reserve/disabled behavior, and
rejected candidate without modifying original revision. Existing Python
contract comparisons remain required.

Conservative differences: always stage before verify (even if immediate
verify is possible); verified proof remains in a pending row until the
separate promotion package, original Python may reverify that row. Stable
provenance required for durable candidates, exact serializer and graph
replay checks may reject legacy ambiguous candidates. No terminal candidate
resurrection by identical content, no concurrent worker admission lock
during paid call, no persisted raw generation reply before candidate
storage (in-memory report can retry local persistence). Caller provides
current chapter glossary; live manager ownership, invalid-context review,
deterministic terminology repair, final revision/file/map promotion and
repair links remain pending. No new dependencies, original Python edits or
live requests. CI pending.
