# M07: file source identity / TXT structure / EPUB export candidate

Parent candidate PR #14. Original Python unchanged.

- Port file source fingerprints, synthetic chapter URLs, document remap and imported translation identity. SHA-1 retained solely for matching legacy identifier format, not a security primitive.
- Port N21 document materialization to TXT, retaining direct TXT path if unchanged. Stage derived output and EPUB archives before replacement.
- TXT structure: selected regex and context indent, Python splitlines and character offsets, preamble/stats, stable physical boundaries, manual rename/add, merge false boundary and undo; original text retained. Full automatic marker discovery and Python-only regex constructs, forced renumbering and GUI interaction remain open. Invalid Rust patterns fail explicitly rather than pretending no chapters were found.
- EPUB 2 creation: metadata, manifest, spine, NCX, resources, cover, first stored mimetype. Import resource payloads from existing archive. UUID provided by caller; no mutation of original archive. Reject absolute/escaping paths and duplicate package entries before output. MIME mapping covers common resources; uncommon MIME platform differences remain open. Resource limit inherited from PR #14.
- Tests use original Python file helpers, actual analyzer class compiled from source AST (no Qt), original EpubCreator, structural archive comparison and Python reopening the Rust output. Manual edit fixture checks the prior false-marker regression contract. Tests use synthetic inputs only.
- Deferred: catalog portfolio database export, EPUB update/rename reference rewriting, full DOCX chapter exchange, auto-detection/renumber and final HTML publisher rewrite. File paths restricted to valid Unicode; not arbitrary inaccessible or nonstandard Windows paths.
- Status: candidate, CI pending.
