# M07: native chapter exchange

Candidate, CI pending. Original Python unchanged; parent PR #15 accepted.

- Existing full_cycle_app DOCX v1 bookmarks, metadata, styles, chapter indexes and source hash. Preserve paragraph order, Word tab/br/hyphen, translated/source variants.
- Existing ZIP v1 manifest, UTF-8 working/original and text/HTML copies, hashes and normalization/translation metadata. Preserve external edit semantics and invalidate obsolete translation provenance.
- Existing ProjectStore snapshot SQL and full translation import operation, atomic batch. Offline profile required; no implicit schema creation. Mismatched source requires explicit confirmation at Rust application entry point (Python UI owns the confirmation). Duplicate/invalid indexes and oversized DOCX v1 bookmarks rejected; archive/Word exports stage and replace rather than write directly. These safeguards are intentional, not silently counted as full behavioral equivalence.
- Differential CI compares original Python export vs Rust package structure, reads Rust output using Python inspector, compares paired unchanged/edited imports and persisted rows, rejects cross-source import without confirmation. Timestamp normalization only checks presence; no GUI/MS Word live test.
- Limits: Unicode paths and typed JSON, existing schema, no archive extraction, per-member 128 MiB cap inherited. No live publish. Full catalog export, EPUB updater, TXT auto-discovery/renumber and final HTML publish transformation remain open.
