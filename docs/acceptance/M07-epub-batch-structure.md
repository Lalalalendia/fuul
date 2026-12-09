# M07 — legacy structural validation and full marked XHTML candidate

Python reference 1d137e2da8e8ede685e4194e6a45670ecd29a3a5.
Original text.validate_html_structure, prettify_html_for_ai, repair_unbalanced_paragraphs,
and ResponseParser.unpack_and_validate_batch.

Ports body/html wrapper checks, conditional paragraph repair, heading-count
allowance (one new heading type), exact links/list counts, source-relative
shortness, Cyrillic requirement, zlib repetition check, and explicit BR-driven
source normalization. The validator returns the repaired candidate HTML.
Terminology consumes the validated body. Structurally rejected or incomplete
chapters cannot yield restored bodies. The local worker assembles full marked
XHTML only for chapters whose terminology was checked and not blocked.
It checks exact path/source hash and preserves the original outer document
bytes (including declaration, namespaces, head, and trailing data). No
revision, queue completion, provenance or remote publication is authorized.

26 new direct Python comparisons per OS: 22 structural outcomes (including
paragraph repairs, heading BRs, repeated text and shortness), four normalized
DOM-equivalent full document assemblies. Tests cover ambiguous/missing bodies
and source identity mismatch, and extend the actual EPUB/SQLite replay test.

Explicit implementation differences: the HTML tokenizer and source
normalization are not yet exhaustively compared for malformed markup; stable
heading-order diagnostics when several headings differ; Rust zlib-rs and
Python zlib may produce different compressed sizes (the 90% threshold is
unchanged; only the numeric percentage is normalized in the oracle).
Original outer-shell bytes are preserved instead of reserializing the whole
document; malformed/ambiguous body shells fail closed. Force-accept bypass
remains unimplemented. Directly uses flate2 1.1.11 already locked transitively
(no new package version); original Python files unchanged. No live calls.
Pending: final marked completeness against restored source, source-owned
provenance, final publication cleanup, idempotent revision and queue commit.
CI pending.
