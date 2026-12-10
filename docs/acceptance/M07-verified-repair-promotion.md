# M07 — verified repair revision and local XHTML promotion

Frozen Python: 1d137e2da8e8ede685e4194e6a45670ecd29a3a5.
Original RepairVerifyProcessor, persist_pending_repair_candidate_verdict,
record_repair_link, record_translation_with_provenance.

Promote only a retained all-resolved scoped verification proof. Rebuild the
exact original scope, candidate bytes and provenance; re-evaluate the current
chapter glossary and final publication gate. Insert a separate revision, its
complete provenance, copy unresolved findings that were not in the resolved
scope, resolve only the verified original findings/pending marker, insert
original revision_repairs lineage, settle candidate and reject the old
revision in a single immediate SQLite transaction. Existing draft text is
immutable; unrelated warnings retain review_required rather than falsely
claiming quality acceptance.

Project-local promotion acquires the original map lock, requires the original
EPUB bytes and existing mapped draft file, rejects mismatches/newer revisions,
and atomically replaces the local XHTML only after SQLite commit. The map
already points to this exact file and is not rewritten. If file write fails
after DB commit, accepted candidate + exact lineage enable idempotent retry
without another provider request or duplicate revision. Accepted replay
checks current final revision and full provenance. Two offline real EPUB and
SQLite tests simulate the DB/file crash gap, replay, remaining warning,
external local edit and stale revision. Existing Python parity retained.
No changes to frozen Python, schema or dependencies.

Conservative differences: DB-first commit and separate filesystem write;
no cross-resource global transaction. Existing mapped regular file required
(no automatic unmapped-path fallback), no arbitrary overwrite. If final
cleanup changes verified XHTML bytes, require review instead of invalidating
provenance; invalid context remains pending. Prior identical unlinked result
revision conflicts fail closed. Explicit offline project ownership required;
manager task ownership, concurrent edits by Python/external processes, manual
review and deterministic repair remain pending. No remote publication or
live calls. CI pending.
