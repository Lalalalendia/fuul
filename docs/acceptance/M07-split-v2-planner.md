# M07 proactive DOM splitting and split-v2 leaf state candidate

Depends on #57. Port the original split_html_for_unit_target, ratio fallback,
tag-index merge path and merge_retry_translations, including nearest boundary,
text-node splitting on Unicode code points and balanced target based on the
minimum provider leaves with ties-to-even rounding. Reuse existing canonical
unit splitter and DOM. Compare five representative documents, three unit
targets and three ratios plus successful merges against frozen Python.
No new dependencies.

Build the original pending_leaf / branch / complete_leaf shape with stable
leaf job ID (chapter and log prefix hash), ordered canonical source IDs and
offset. The caller supplies cleaned original HTML and independently retained
canonical IDs. Prove concatenated leaf text units are exactly the original
source sequence. If cloning duplicates a translatable header or changes unit
boundaries, refuse the split rather than misassign canonical IDs (explicit
safety deviation from Python). Unsplit leaf remains possible when original
proactive algorithm finds no progress; hard envelope still required at send.
Retain completed leaf coverage in a private additional field. Local record
requires a verified full coverage checkpoint, rebuilds HTML/provenance using
the already ported planned pipeline, and refuses replacement of complete leaf.
Restore reconstructs original plan and verifies each completed leaf from its
coverage; pending returns only unfinished siblings. All-leaf merge verifies
ordered global provenance. No new provider starts or file publication.

This is an offline core, not actual manager/queue integration. Only Rust-built
split-v2 checkpoints with extra immutable parent metadata and retained coverage
are accepted by this strict restore API; older Python split-v2 payloads,
deferred leaves, residual repair across leaves, original apply_prettify and
full parent publication/semantic audit, provider budget stop and emergency
epub_chunk tasks/assembly still require porting. Leaf scope validation uses
the existing chapter pipeline (not a substitute for full semantic equivalence).
Three Rust tests and original Python split/merge comparisons pending locked
Linux/Windows CI.
