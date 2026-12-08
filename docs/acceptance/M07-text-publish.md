# M07 TXT discovery and publishing preparation

Candidate; CI pending. Parent PR #17 accepted. Original Python unchanged.

- Port deterministic TXT wizard number extraction, first/middle/last sampling, physical and semantic scoring, CJK/English/Roman recognition, anti-markers and top-30 candidate output. Native branch intentionally does not emulate optional Microsoft Recognizers. CPython 3.13 invalid global-inline-flag patterns remain skipped; equal-score candidates use deterministic lexical tiebreak rather than Python set iteration.
- Preserve explicitly selected TOC and legacy renumbering (including preamble position). Escaped XHTML generation corrects legacy unescaped literal ampersands/angle brackets; source text remains unchanged. UUID and book title supplied by caller.
- Normalize translated heading using source chapter number, split heading and HTML body, preserve existing remote Rulate chapter identity, remove only first duplicate heading block, strip identical leading title from plain snapshot. Uses existing html5gum tokenization and a fragment tree; arbitrary malformed HTML, full BeautifulSoup serialization, Unicode casefold corner cases, special-title rule settings and optional recognizers are outside acceptance. No remote publication or HTML sanitizer.
- CI executes actual headless TXT analyzer/helper AST from immutable Python, disables optional recognizers explicitly and compares published payloads against original Python. Check EPUB XML body roundtrip, including literal text and preamble. Original baseline audited by CI.
- Remaining file work beyond accepted scope: GUI integration, optional recognizers, nonstandard HTML and archive formats. Next functional area: translation provider/glossary and orchestration.
