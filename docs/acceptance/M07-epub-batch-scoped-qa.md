# M07 — project-scoped HTML batch prompt and local terminology QA

Python reference 1d137e2da8e8ede685e4194e6a45670ecd29a3a5.
Original PromptBuilder._build_batch_translation_context,
format_batch_translation_context and ResponseParser.unpack_and_validate_batch.

A caller-supplied project glossary snapshot (base, chapter version rules,
authority, optional chapter memory) is compiled independently for each original
EPUB chapter. The original numbered prompt sections are reused. The retained
paid reply is assessed locally against the current chapter-scoped glossary and
exact original matcher spans, with the original legacy DOM-count alignment
heuristic. Completeness failure is not a terminology success. Blocking findings
or unavailable authority suppress restored_body; other chapters remain candidates.
The old context-free API remains available but explicitly reports NOT_CHECKED.
No chapter is completed, registered or remotely published.

Six direct Python prompt comparisons per OS (normalize JSON object key order,
not prose or values). Integration test exercises an actual EPUB/queue/RPD ledger,
chapter-local version, advisory term, mixed success, and SQLite reopen without
another provider call. The actual desktop context manager remains pending:
caller supplies a snapshot; current context is recompiled on resume, not frozen
in the paid checkpoint. Structural validator can transform HTML in Python and
is still pending, as are full XHTML restoration, canonical provenance and
durable registration. No new dependencies, original Python edits or live calls.
CI pending.
