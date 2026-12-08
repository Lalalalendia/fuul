# M07: book text / ready translation candidate

Base: 79487a8611683f0e7d6f5ce13204916032ece16b. Original Python unchanged.

- Document conversion: TXT, N21 header normalization, DOCX Word paragraphs/tables, optional empty lines/textboxes, deterministic ZIP/DOCX selection, HTML text extraction, FB2 with permissive HTML token fallback.
- EPUB: container/OPF spine, navigation filtering, filename fallback, canonical title ordering, selected internal paths and body-only rows.
- Ready translation: preserve explicit chapter number, natural filenames, remove matching first heading, plain text HTML escaping, prepared translation conflict/hash fields. Storage-core remains responsible for conflict and atomic write checks.
- Dependencies: roxmltree 0.20.0 and html5gum 0.7.0 (default features disabled), versions and checksums from crates.io-index; existing ZIP and serde_json.
- Scope limits: no GUI, no TXT regex wizard or EPUB writing, no catalog JSON export, no final publishing HTML DOM rewrite, no stable source URL/mtime fingerprint calculation here. EPUB member size and internal path preserved, chapter URLs deferred; exact arbitrary malformed HTML/encoding, Unicode filename collation, nonstandard archives and error strings not yet accepted. Limit 128 MiB per extracted archive member, explicit error instead of truncation. No files extracted to disk.
- Test: `python tools/migration/parity/run_book_text.py --candidate rust/target/debug/book_text_probe --out core-evidence/book-text`. Uses original Python and fixture files, compares JSON outputs and expected error outcome (not exact wording). Same CI Linux and Windows.
- Status: candidate, CI pending. Full subsystem not accepted.
