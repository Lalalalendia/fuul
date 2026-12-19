# M08E — native read-only card candidate

Status: candidate. Not visual parity or release approval.

Python Windows reference CI 48862855587 artifact 16563564341 inspected: 10 card PNGs and widget manifests, all eight tabs, real modal double-click and two sources. Card 1155×720, 96 DPI, Qt 6.12.0. Original Rulate image SHA256 0bb42a57e45d099a9f87a2becbda14e398c4d020e10366dbbf3f2fa067b0fe10. #122 Windows/Linux read parity passed.

Native candidate opens a modal card from the current visible project row and account, uses the same original top-level tab order, overview splitter, source list, separate Rulate/source tables and toolbar placement. All not-wired external/destructive actions are disabled. URL copy and selection-to-end are local only. An independent one-shot Rust reader process uses the existing scoped query-only API and no writable profile/session. Each request is generation-bound; a rapid source switch cancels stale reads. The dialog does not block the GUI while reading. No production writes or network calls.

The native CI adds real double-click, eight-tab structure, sparse TOC, source switches including rapid changes, N:M links, close, three PNGs and a database hash check on a new disposable profile. No changes to original Python, dependencies or schema.

Remaining: seven top-level pages (explicitly marked unported), external catalog TOC merge, full glossary reconciliation, exact formatting/numbering, source and Rulate editor links, user preferences, action dispatch and same-platform screenshot review. The cached source states are explicitly distinguished from the complete external catalog TOC. Native read-only first tab is not full M08E completion. Original Python Windows restore FAIL remains visible.
