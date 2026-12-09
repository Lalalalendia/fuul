# M07 independent emergency epub_chunk provider worker candidate

Depends on #61. Original EpubChunkProcessor wraps the raw child body and
uses the shared translation machinery, with recovery metadata at index 8
and ordinary unsplit job j0. This package connects the existing admitted
Gemini executor, original coverage prompt and verified response decoder
(shared with primary and split workers) to that independent task.

Before sending, reconstruct the original emergency split from the actual
EPUB and validate exact child text, index, prefix/suffix and optional
generation hash. A paid usable response commits its coverage checkpoint
before rendering, preserving the original first eight payload elements
and the private generation metadata. Local settlement reconstructs the
source, applies only verified unapplied repair rows, runs the same coverage
and deterministic checks, and either atomically holds the child with
repair jobs, or writes chunk_results and marks it completed in one SQLite
transaction. The existing ChunkAssembler registers the full chapter
after all independent children complete. No invented parent provenance.

Explicit step-driven API (CHUNK_PAID -> DEFERRED or CHUNK_COMPLETED)
rather than Python's recursive execution. No new provider start on a
saved checkpoint, bounded residual debt rounds, and stale-owner CAS.
The caller handles provider stops, retry policy and snapshot flush. This
supports nonempty unsplit chunks of <=80 provider atoms; nested proactive
split inside an emergency chunk, old legacy partial/split checkpoints,
optional prettify, and no-text pass-through remain open. Legacy raw child
tasks must match the exact original two-way split; ambiguous or changed
source fails closed. No live requests, no new dependencies. Full crash
atomicity across ledger/snapshot/project files is not claimed.

Two integration tests exercise actual EPUB, RPD ledger, queue snapshot and
partial repair -> completed chunk -> original chapter assembly, as well as
changed-source rejection before charging and provider stop without results.
Locked Linux/Windows CI and strict architecture acceptance are pending.
