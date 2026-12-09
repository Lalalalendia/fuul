# M07 EmergencyTask and ChunkAssembler candidate

Depends on #59. Port frozen Python brute_force_split (raw midpoint under 500
characters, prioritized HTML/whitespace boundary otherwise), body extraction
with hidden markup masking, emergency two-child payload and dominant parent
error inheritance. Unicode code-point offsets are converted to UTF-8 byte
boundaries. ASCII tag case matching avoids Unicode lowercase expansion of
offsets. Raw splitting may cut markup exactly as Python does; this is not
the DOM-safe proactive splitter. Original Python helper comparisons: twelve
split and nine body cases per OS.

Owned parent failure and both priority children commit atomically. New child
payloads retain the original first eight elements plus private generation
and source-hash metadata. This extra metadata changes Python retry detection;
direct old-Python execution of new Rust-generated emergency payloads is
not certified. Caller supplies child IDs and invokes only after worker
policy permits emergency split. Original error-history most-common tie
is resolved by first recorded error. No destructive operation before
commit; stale owner or duplicate child IDs cannot create half a set.

Discover all complete sets with results, validate indices/total/prefix/suffix
and exact EPUB/chapter/generation. Legacy unbound Python chunks are admitted
only if one unambiguous exact index set exists for that EPUB/chapter.
Do not mix books or independently failed parent generations. Reconstruct
exact original before assembling, select majority provider (tie by earliest
chunk), use configured provider suffix, register output + original quality
revision and map, then atomically replace completed chunk tasks and exactly
matching failed parent with a completed EPUB. Original emergency assembler
does not persist canonical provenance, so do not invent it. Optional Python
prettify and legacy multiple ambiguous assemblies are not replicated.
Existing Rust offline ownership/overwrite/path restrictions remain.

The queue and project resources are not one crash-atomic transaction:
failed map/file/revision leaves chunk results available for idempotent retry.
Queue snapshot flush remains caller-owned. Two additional SQLite/EPUB integration tests cover rollback on a duplicate
child ID, stale ownership, inherited error, snapshot restore, corrupt map
retry, original revision/output, idempotent replacement and cross-book or
ambiguous legacy sets. No live calls, no new dependencies.
The independent epub_chunk provider worker and its checkpoint/debt path,
automatic manager dispatch, emergency retry barrier and full Python end-to-end
parity remain subsequent work. Require locked Linux/Windows CI.

Current complete-set discovery scans the chunk tasks; manager integration
can later use a targeted indexed lookup if measurements justify it.
