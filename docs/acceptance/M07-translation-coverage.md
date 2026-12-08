# M07: explicit coverage, scoped repair and checkpoints

Candidate; CI pending. Parent PR #21 accepted. Original Python unchanged.

- Port original source-aware HTML/entity/Markdown cleanup, literal markup occurrence budgets, internal marker leaks, whitespace and empty-salvage diagnostics. Preserve author-owned markup-looking text; no model-owned DOM rendering.
- Parse arrays, object envelopes, JSONL, fenced response, adjacent JSON objects and structurally safe suffixes. Record malformed lines. Port contiguous coverage, render-domain contract, first proven segment wins, CJK advisory, meaningful target checks, legacy empty units and missing debt.
- Multi-job routing, single-job fallback and unambiguous single-edit transport ID repair. Unknown/ambiguous IDs rejected. Rebind only exact source identity; same leaf checkpoint hash and original legacy universe validation.
- Repair replaces an exact atom scope, never appends over an accepted segment; rejects partial many-to-one overlap. Document-scoped target provenance IDs and legacy provenance normalization retained.
- Deliberate additional corruption guards: duplicate/empty atom or wrong caller-owned job, overlapping/empty checkpoint segments, duplicate coverage within a repair result. These are explicit safety-tightening cases, not claimed byte-for-byte legacy malformed-data behavior. CI exercises them separately.
- Python/Rust comparative fixtures call original implementations. No live provider calls, real book data, or secrets. No new dependencies.
- Still open: final source-owned HTML render plan, near-duplicate/contamination and alignment-debt detector, publication gates, prepared media/link placeholders and single-flight caches, semantic preflight ledger, provider execution. Do not treat complete coverage alone as proof of publication readiness.
- Limitations: typed provider payloads, ordinary JSON/JSONL, original regex behavior for conventional Unicode input; pathological non-string values, unusual Unicode line boundaries and malformed HTML entity behavior not accepted.
