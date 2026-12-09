# M07 project-local quality storage candidate

Depends on #53. Copy all eleven current Python tables and fifteen indexes
from TranslationQualityStore._create_schema, existing project-local
translation_quality.sqlite filename, WAL, foreign keys and timeout.
Reuse source-core canonical units and original normalized path + exact SHA-256
document identity. Register immutable source snapshots idempotently; backfill
units on access for a document without units. Existing older schemas lacking
required columns fail before transaction commit; original legacy migration,
automatic full-database backfill, and legacy edge materialization remain
separate. No destructive migration or Python source changes.

Record translation revision and complete many-to-many provenance in one
transaction, exact source text/document ownership, full translatable coverage,
duplicate/conflicting fragment/slot rejection, legacy one-to-one projection.
Reusing a revision preserves nonpending quality state and first provider.
Expose read operations, quality status, batch unresolved finding dedup with
original evidence layout for ordinary JSON, source ownership, atomic rollback
and resolution. Empty provenance remains permitted by original API. Typed
input rejects unsupported malformed fields rather than emulating all Python
coercions. Current schema only; repair-link/candidate lifecycle, manual
alignment and terminology memory, post-review/reporting, automatic status
refresh and semantic audit integration are not implemented yet.

Two Rust integration tests and direct original Python stateful comparison,
including schema inspection and cross-opening both database files. Six
final queries are checked in each direction. No live calls
or new external dependencies. Candidate not accepted until locked Linux and
Windows CI. Actual XHTML/translation_map persistence, binding source-unit IDs
into finalization and completion of queue tasks remain subsequent work.
