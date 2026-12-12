# M08E — card diagnostics and glossary view

Candidate; CI and visual acceptance pending.

Observed #123 Windows native screenshots versus #122 Python: 1150×649 versus 1155×720; layout of overview and two TOCs matches structurally, not pixel parity. Native screen-fit remains bounded; no forced height that would exceed available desktop. DB before/after hashes identical. Rustfmt module-order issue fixed on #123. No baseline waiver.

This package restores Rulate numbering checks (malformed, duplicates, gaps, backwards) and source title duplicate checks using existing Rust Unicode NFKC/casefold. It displays original labels/colors and exact Rulate sync counter. Source diagnostic is explicitly partial for non-local catalog sources. Links are indexed once and updated without resetting Rulate selection on source switch.

Glossary tab matches original table, 100-term pagination, three column sort, blank-last ordering and original toolbar locations. Read-only JSON authority precedes SQLite; valid legacy object files and absent/empty/corrupt fallback are supported, discrepancy is explicit. No repairs, saves, generation, external import/export or other mutation. File reads are scoped after account/project ownership check, expected profile-relative project folder only, checked path aliases and file size. Unsupported/malformed file falls back with warning; full Unicode/legacy-format edge-case parity still requires acceptance.

CI tests same 1-term fixture and a 105-term JSON fixture that differs from SQL, paging, global sorting, legacy/corrupt/empty fallback, diagnostics, cross-account rejection and immutable data. Six card tabs, external TOC merge, editors, action dispatch, live workers and full visual/function parity remain pending.

## CI repair

#124 initial gate reported three rustfmt errors and seven architecture regressions. Chapter diagnostics now reside under the existing document-owned chapter_numbers module; no policy or threshold changes. Glossary path checking split into independent directory/file checks and visibility reduced to avoid a parent-module dependency cycle. The first native check failed comparing a file inventory before and after the first read. Local SQLite reproduction (WAL DB, closed writer, mode=ro and query_only) created a zero-byte WAL and 32768-byte SHM while preserving the database hash. This is a plausible cause, not proof about the old CI. Revised test logs sidecar sizes, compares all durable bytes including any nonempty WAL, and explicitly exercises a live writer with committed, uncheckpointed WAL data; read-only GUI and independent DB hash tests are retained. Results pending.
