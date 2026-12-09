# M07 original EPUB project registration candidate

Depends on #54 (76/76 original comparison operations passed initially;
formatter rerun pending). Original EpubSingleFileProcessor uses
output_folder/internal_dir/stem+file_suffix, TranslationQualityStore and
translation_map.json mapping normalized chapter path -> suffix -> relative
path. This package connects the accepted single-EPUB deferred coverage path:
rebuild from owned original and checkpoint, verify source at commit, map
ordered translatable source units 1:1 with exact text, bind the original
document/source-unit identities and full provenance, register the
deterministic_accepted revision (the original no-semantic-audit branch),
write exact XHTML and register map, then mark the owned task completed.
No remote publication. No provider starts.

Offline project owner only. The caller supplies a project-relative output
directory, suffix, provider, timestamp and explicit overwrite permission.
Reject traversal/symlink output, malformed existing map and different
existing output unless overwrite is approved. The original Python allows
external output directories and overwrites by default; this candidate
does not silently do either. Rust map updates serialize through a sidecar
file lock; the Python manager has its own in-process lock, so concurrent
Python/Rust writers are not supported. The queue lock holds ownership
through the local commit; do not make network calls inside this boundary.
Revision -> atomic file -> atomic map -> queue completion deliberately
changes original file-before-revision order. These independent resources
are NOT one crash-atomic transaction. Failure can leave an unmapped
revision/file; same-content retry is idempotent. Explicit overwrite has
a remaining interrupted replacement risk for an old mapped version.
Crash journal/reconciliation and snapshot flush before reporting durable
completion belong to M11/manager integration; no claim of solved crash
atomicity. Semantic audit, repair candidate lifecycle, legacy migration,
chunk/batch and primary worker paths remain open.

One integrated synthetic EPUB/SQLite/file/map test in addition to prior
finalization tests: corrupt map fail closed, exact mapped file/revision,
canonical provenance and completion only after successful registration.
No new dependencies. Full original Python end-to-end equivalence and
locked Linux/Windows CI pending.
