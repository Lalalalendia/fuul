# M07 catalog and EPUB updater candidate

Original Python unchanged. CI pending.

- Native read-only portfolio across internal, standalone and explicitly selected external SQLite catalogs; no title guesses, no numeric ID collisions, original source-URL verification and explicit link fingerprints, ambiguous reviews, selected funnel stages and primary source counts.
- Catalog JSON export keeps original field allowlist, validates selected keys, checks book identity again before writing details, stages output and preserves existing file on errors. No credentials, account names or publication bodies in JSON. Per-book detail streaming as in original.
- EPUB replacement preserves archive resources, updates original relative references, NCX labels, navigation anchors and replacement document title, including in-place save after input handle closure. Duplicate/missing/escaping paths and destination collisions rejected.
- XML rewrite intentionally requires well-formed replacement XHTML and NCX/nav markup; malformed HTML updater behavior is not yet accepted. Reference substitution follows original legacy string replacement semantics; arbitrary URL encoding/Unicode casefold and exotic archive metadata are outside acceptance. No GUI/live publication.
- CI compares actual Python portfolio/export and EPUB updater outputs (semantic XML, binary members, order and unchanged originals). Tests use only synthetic databases and archives.
- Still open: TXT automatic marker discovery/forced renumber, final publishing HTML normalization, GUI integration.
