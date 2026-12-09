# M07 single-EPUB local finalization candidate

Depends on #52; #51 merged at ce031311 (9/9 jobs). Original Python
EpubSingleFileProcessor / _resume_coverage_v2: rebuild the source coverage,
read terminal debt results, refuse failed debt, apply completed corrections,
render and finalize locally. Reuse accepted chapter pipeline and bounded
EPUB member reader, exact source fingerprint, rebuilt atom scope and DOM
contract. Recheck each completed durable debt hash in SQLite and the
declared atom IDs/source strings against the rebuilt atoms; invalid crossing
repairs fail closed instead of silently vanishing. No provider or RPD start.
Use the same render/QC/provenance path as existing recorded-response tests.
Return residual NEEDS_REPAIR instead of a final file; full residual-debt
materialization and completeness/context-window planner remain pending.
Explicitly support only a single epub task with coverage_v2, deferred and
finalize_only checkpoint. Split-v2 and chunk parents, source-unit-ID
mapping for original quality-store documents, semantic audit and quality
revision persistence remain to be ported.

Original single EPUB output uses XHTML plus TranslationQualityStore and
ProjectManager's translation map, not source_chapters of the Rulate DB.
Do not write a Rulate row or falsely mark the queue completed. For now a
private internal content-addressed review JSON bundle contains the exact
HTML, QC, provenance and source/task identifiers. Recheck exact owned
task/debts while writing the immutable atomic staging artifact. Identical
retry is idempotent. Caller supplies an independently retained source hash
and owns the private directory; legacy checkpoints without a trustworthy
fingerprint cannot be accepted by guessing a hash. The artifact is new
internal staging, not a Python project format or publication. Actual
quality-store schema registration, original output naming/map and durable
completion after successful persistence are next. Two integration tests
exercise an actual synthetic EPUB, queue and local rendering, review retry,
stale owner, changed hash and terminal failure. No new dependencies or
live provider requests. Locked CI pending.
