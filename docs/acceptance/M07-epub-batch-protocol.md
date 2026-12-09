# M07 original EPUB HTML batch protocol and queue partition candidate

Depends on #62. The original EpubBatchProcessor is not a multi-job JSON
request: it uses chapter-local TSEG/TSRC and media maps inside numbered
HTML-comment boundaries. Port the frozen prepare_batch_for_api payload,
batch_instruction, custom template, dynamic language examples, exact
TSEG block example filtering and original QA contracts. Caller supplies
the original filtered chapter-scoped glossary and system instruction
selection. Numeric boundary sequence is fail-closed for duplicates,
reordering and unexpected indices; missing boundaries affect only chapters
without both adjacent markers. Original outer fence and body extraction
preserve inner HTML. Non-ASCII numeric boundary IDs are rejected as
unrecognized numeric IDs (strict deviation from Python Unicode int).
Source HTML containing reserved numeric markers is rejected before sending.

Original queue replace_batch_with_results: atomically insert successful
completed epub tasks, remove an entirely successful batch, or preserve
the same in-progress task ID/history and reduce failed paths to one epub
or smaller epub_batch. Caller-supplied stable completed IDs; exact
partition/duplicate validation and stale owner CAS. Paid-response
checkpoint retains original ordered source hashes and raw response
before any local effects; verify actual EPUB on save/commit. This private
batch_html_v1 checkpoint is not a legacy Python payload. Local project
files and quality registration must be complete before calling queue
replacement. The current component deliberately DOES NOT accept or
publish a chapter merely because boundaries are valid.

45 original Python boundary/prompt/combined-source comparisons per OS
and six Rust tests for isolation, missing/invalid boundaries,
transactional queue replacement and actual EPUB/queue snapshot reopen
with a paid batch response. CI pending. No new dependencies,
no changes to original Python, no live requests. Next worker package:
original per-chapter TSEG/TSRC salvage and validation, deterministic QA,
body/media restoration, canonical provenance, independent publication
and paid batch resume with real admitted executor. Progress accounting,
semantic audit, context selection, and old checkpoint import remain open.
