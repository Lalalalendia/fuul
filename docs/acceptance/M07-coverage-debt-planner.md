# M07 coverage debt planning and residual recovery candidate

Depends on #56. Original CoverageOperations: legacy empty alignment, missing
debt suppression, completeness detection for fully covered domains (40 source
characters / 0.25 length ratio, meaningful text), structural phase-shift
window (gap <=1, <=12 atoms, <=2400 characters), single completeness window
with right-side preference and bilingual read-only neighbors. The worker
path runs this detection before local DOM/QC finalization; the existing
offline finish probe remains unchanged. Exact source, contiguous/noncrossing
repair scopes and disjoint ownership remain enforced. Already covered legacy
empty markers are ignored to prevent requeue after their repair (conservative
deviation from retained legacy marker list). Unresolved overlap outside the
original bounded windows still fails closed, not a guessed repair. Twelve
new direct original Python planner comparisons per OS.

Residual results fold completed repair rows into the next coverage checkpoint
and retain the old rows for audit. Applied IDs prevent replaying historical
repairs onto later scopes. New round IDs avoid collisions. New checkpoint and
new jobs commit together under the same queue ownership transaction. The
original repeated-completeness terminal check is retained; no-progress
coverage also stops (conservative deviation). No new provider start from
the local recovery path. Queue snapshot flush is still the manager's job;
no cross-resource crash atomicity claim. No new dependencies or live calls.
Pending locked cross-platform CI, architecture gate. One additional actual EPUB/queue test exercises a partial
primary, duplicate neighbor repair, residual completeness window, retained
history and completion without another primary start. Batch/split, semantic audit and manager remain open.
