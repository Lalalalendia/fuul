# M07 — full paid HTML batch local registration

Python reference 1d137e2da8e8ede685e4194e6a45670ecd29a3a5.
Original build_translation_provenance, EpubBatchProcessor.execute and
TaskManager.replace_batch_with_results.

Build one-to-many target DOM fragments from canonical TSEG order (exact,
hash recovery, single typo, affine offset, including original repair report).
Bind marker text and hash to exact canonical SQLite source-unit IDs, not
fabricated local marker IDs. Repeat completeness after restoring media and the
full document. Strip service markers, clean the original visible dash-arrow
artifact and apply the existing final publication gate.

Queue::publish_paid_batch takes the owned retained response, a project-local
glossary snapshot and ordered caller-supplied completed IDs. It re-evaluates
the entire response locally, preflights IDs and destination collisions,
registers eligible chapters using existing durable QualityStore/map/output
persistence, then partitions the original task under the same queue lock.
A rejected chapter retains the original residual task ID and history. No
external Rulate/Boosty publication or live API calls.

12 new direct original provenance comparisons per OS (24 total), including
nonlocal canonical IDs, split fragments, repaired markers and invalid sequences.
Real EPUB/SQLite test exercises retained response across snapshot, stale owner,
invalid map and local retry, canonical edges, output/map and failed residual.

Conservative differences: storage errors retain the entire paid checkpoint
rather than immediately discarding the failed chapter's paid text. Project
DB/file/map writes are separate from the queue transaction; retries with the
same project/context and bytes are idempotent, not globally atomic. A context
change during replay requires separate manager recovery policy. Reject canonical
source text/hash mismatches and case-insensitive duplicate output stems instead
of guessing. Provenance uses physical DOM text ordinals; pathological malformed
markup or equal duplicate sibling identity may differ from BeautifulSoup.
Force-accept, optional source-aware prettify, semantic audit and actual desktop
manager wiring remain pending. No new dependencies or frozen Python edits.
CI pending.
