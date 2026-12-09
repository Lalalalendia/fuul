# M07 initial queue planning and checkpoint owner candidate

Depends on #47; #46 is merged. Match original GlossaryOperations bounded
EPUB signature: decimal file size + first 8192 bytes + last 8192 bytes only
when size exceeds 16384; MD5 for compatibility, never cryptographic trust.
New pinned md5 0.8.0 dependency, no transitive dependencies; locked download
must be verified in CI. Missing/unreadable file fails rather than treating
a sentinel as a valid identity. Original public snapshot API retained,
file-based wrappers added.

Initial explicit replacement deduplicates normalized single/batch EPUB paths,
keeps first occurrence, trims duplicate chapter lists, preserves other
payloads and metadata and inherits error history in one transaction. Caller
supplies task IDs; malformed EPUB paths fail closed. No per-request DB disk
writes: in-memory queue has a commit revision, advanced only after changed
transactions commit. One owned checkpoint thread coalesces dirty revisions
on the original 750 ms interval, saves an exact revision, retries failed
writes, offers blocking explicit flush and final shutdown barrier. First
interval publishes a snapshot even without an intervening write. Source
identity is checked again before each write; change fails closed. Drop is
best effort; owner must call finish to observe failures and stop workers
before the final barrier. It is the caller's duty to restore an existing
snapshot before attaching a checkpoint owner and to avoid competing writers.

Two Rust integration tests for background and final checkpoint, failure
preserving old data, retry, no redundant snapshot and source protection.
40 Python/Rust comparative combinations (8 file sizes, 5 planning cases)
per OS using original signature and dedup methods. The Python comparator
does not emulate the thread scheduler. No real API calls. Full debt
claim/finalization, scope hash, glossary phases, manager orchestration,
and live chapter pipeline remain open. CI pending.
