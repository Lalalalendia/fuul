# M07 — original semantic audit payload, evidence and persistence

Reference 1d137e2da8e8ede685e4194e6a45670ecd29a3a5.
Ports semantic_auditor's bilingual payload, stable many-to-many provenance
validation, DOM fallback, original prompt, exact excerpts and paired slots,
categories and severity, confidence, deterministic finding key, and all runtime
evidence demotions. Glossary/book evidence must match the cited source text.
External knowledge, unsupported canon/gender, hedges and low confidence become
review-only as in Python. Partial or malformed JSON is not repaired into a
successful audit. Unavailable audit carries a warning. QualityStore persists
auditor identity, deduplicates unresolved findings and preserves the original
status decision based on all existing unresolved findings.

Direct original Python comparisons: stable/split/merged/fallback payloads,
invalid alignment graph, prompt prose and parsed JSON sections, accepted and
rejected findings, authority, uncertainty, invalid JSON and unavailable
response. Additional real SQLite parity operations exercise the original
persist_semantic_audit on both databases, including replay and unresolved
findings after an empty audit.

Conservative differences: JSON prompt object key order is sorted rather than
Python insertion order (oracle normalizes only the JSON sections), malformed
non-string finding fields fail closed instead of Python str coercion. No
provider execution, auditor scheduling or automatic semantic repair in this
package; the next application step must bind the audited revision identity
and execute the original non-stream, no-system, 4096-token role with quota.
Persistence uses the existing separate findings/status operations, as Python,
not one cross-resource transaction. No frozen Python edits, new dependencies
or live API requests. CI pending.
