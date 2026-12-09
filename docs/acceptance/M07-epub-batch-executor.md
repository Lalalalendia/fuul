# M07 — admitted HTML batch attempt and local extraction

Python reference: `1d137e2da8e8ede685e4194e6a45670ecd29a3a5`.
Original `EpubBatchProcessor.execute`, `PromptBuilder.prepare_batch_for_api` and `ResponseParser.unpack_and_validate_batch`.

Reuses the original batch prompt, caller-supplied system instruction and compiled chapter glossary. Original streaming allowance and partial-generation salvage; one admitted Gemini request via existing key lease, scheduler, RPD and transport. Raw usable response and provider disposition are retained by queue CAS before any boundary extraction. On reopen, exact EPUB chapter hashes and worker ownership are checked; local extraction does not send another request. A candidate is not an accepted chapter. Ambiguous boundaries reject the response globally; missing boundaries remain local.

Tests: actual EPUB, SQLite queue and request ledger; snapshot save/reopen with partial response, one RPD entry, missing boundary; provider failure and duplicate boundary do not mark any task complete. CI pending. No live calls, dependencies or changes to Python. A private checkpoint extends the previous Rust-only batch record with attempt metadata. Unlike Python's immediate processing, steps are explicit; caller must use the existing checkpoint barrier for disk durability. Reject a custom prompt that omits the combined input. Full TSEG/TSRC salvage, QA, provenance, independent publication and manager retry decisions remain open.
