# M07 — original targeted repair and scoped verification contracts

Python reference 1d137e2da8e8ede685e4194e6a45670ecd29a3a5.
Original utils/targeted_repair.py: build_targeted_repair_prompt,
parse_targeted_repair_response, build_scoped_repair_verification_prompt,
parse_scoped_repair_verification_response, apply_targeted_replacements,
_updated_provenance and _audit_after_scoped_verification.

Ports original eligible high/critical and high-confidence medium findings,
legacy finding keys, ordered slot/neighbor context and original repair and
verification prompt prose. Strict complete ID sets; no HTML, duplicate or
foreign slots; verifier must cite an exact repaired excerpt and return one
verdict per original finding. Preserve resolved/rejected/pending aggregation
and filter only resolved original findings. Local edits resolve stable DOM
paths first, otherwise use exact globally unique text, or the legacy visible
slot index without provenance. Update only addressed provenance fragments.
No provider execution, database candidate registration, acceptance, file
publication or manager scheduling in this package.

Direct comparisons against original Python for plan/repair/verify payload,
prompt, JSON validation, scoped audit filter, HTML DOM equivalence and
provenance. 73 additional scenarios per OS; two local regression tests cover
duplicate text with path, stale path and multiple edits in one text node.
No new dependencies or frozen Python edits.

Conservative implementation differences: malformed non-string fields fail
closed, duplicate verification scope rejected. DOM parsing/serialization
uses shared Rust tokenizer; oracle normalizes serializer representation.
Resolve all edits against the original immutable DOM, reject overlaps, check
all visible nodes after serialization; no sequential detached-node
mutation. Exact known paths with stale text are rejected. Prompt JSON object
order normalized only in comparisons. Original deterministic QA after repair,
no-op rejection, API role wiring, durable repair candidates and deferred
verification/promotion remain open. No live calls. CI pending.
