# M07 — original lexical QA, first gate package

Python reference 1d137e2da8e8ede685e4194e6a45670ecd29a3a5.
Ports the actual translation_gates bounded inflection sets, canonical phrase
surfaces, short forms, lexical-family surfaces, adjacent coreference, and
non-entity required terminology decisions from a supplied chapter-compiled
context and exact source-slot map. Preserves warnings when alignment is not
proven and the original nonblocking CJK_RESIDUE high-severity finding.
The existing batch assessment now exposes CJK findings without changing the
completeness result. Context-free callers are NOT credited with glossary QA.
The lexical gate explicitly reports pending entity terms; it is not acceptance.

130 direct Python comparisons per OS: 50 form sets, 7 family base sets,
60 canonical/core/short/family surfaces, 13 non-entity gate scenarios.
The gate test supplies controlled compiled context at the original compiler
boundary; it does not claim end-to-end context compilation/worker parity.
No live provider calls, Python reference edits, new dependencies or publication.
Pending: entity-specific decisions, worker chapter context binding, structural
validation, full XHTML body replacement, canonical provenance, registration.
CI pending.
