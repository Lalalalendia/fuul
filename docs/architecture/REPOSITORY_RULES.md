# FUUL Repository rules (TOR-style)

Baseline: accepted main 5648214f43e4ee9f271a00bb69cfd2c29e9323b4, PR #24.
Python reference: 1d137e2da8e8ede685e4194e6a45670ecd29a3a5. Original src, tests, scripts, archive are immutable.

| Metric | Warning | Hard limit |
|---|---:|---:|
| Production Rust file, formatted physical lines | 400 | 600 |
| Test/probe/tool Rust file | 800 | 1000 |
| Production function/method, formatted span | 60 | 100 |
| Distinct internal module fan-out | 5 | 8 |
| Fan-in | 10 | none |
| Complexity (1 + branches, loop, try, match arms/guards, logical ops) | 10 | 20 |
| Distinct direct external crate dependencies, including target/dev/build | 15 | 20 |
| New cycle edge / forbidden dependency direction / wildcard | none | any |

All thresholds are strict greater-than. Code is measured after pinned rustfmt 1.85.1 on independent Git archive copies. Existing unformatted untouched files may remain until the mechanical format commit; every added/modified Rust file must be formatted. Production source includes inline tests in physical file count; standalone probes/test/tool files receive test limits. Unicode tables/resources and historical Python are not Rust source files.

The AST scanner uses already locked syn/proc-macro2 and serde_json, only in a developer tool, not in production. It collects grouped imports, reexports, relative/qualified paths, explicit qualified paths in macro tokens, function and method spans. File-level graph excludes containment declarations, inline test-only modules, standalone test/probe/tool code and external dependencies. Fan-out is distinct internal target modules, fan-in the inverse; package dependency count/directions come from manifests. This is a conservative static approximation, not a type checker: macro expansion, inferred dispatch, aliases via arbitrary reexport chains and unusual #[path] layouts need separate review. Public API is a warning based on explicit public functions/methods/reexports; not a semver guarantee.

Owners and allowed directions are explicit in architecture/rust-policy.toml. Production cannot depend on developer/test tools. New source-core root modules need ownership. GUI must call application; database/network adapters must be isolated. Future crates require registered owner and allowed directions. No wildcard imports in production; existing debt is ratcheted.

Every PR and main push runs Repository rules. For existing debt, compare formatted current metrics against both the fixed initial baseline and the actual PR base (previous main for pushes). A new over-limit item, higher value on an existing violation, new cycle edge, new forbidden edge or wildcard is a failure. Resolved violations cannot reappear. No editable baseline regeneration/auto-allowlist. Report JSON includes all violations, warnings, graph, file sizes. A move/rename of over-limit code needs deliberate splitting, not a blanket exception. No edits to prior SQL migration files under rust/**/migrations.

Clippy correctness errors block CI; other Clippy warnings are visible but not yet blanket -D warnings (initial debt). Unused external dependencies and higher-level GUI/network boundaries requiring actual future crates are reviewed; no claim that a static path scan proves their absence. No new runtime dependencies or Python changes. Branch protection must be configured separately in GitHub settings if not already required; the workflow itself fails on violations.

Rollout: (1) audit + negative controls, (2) mechanical rustfmt commit, (3) split oversized modules and extract shared DOM to remove existing cycle while running the original Python/Rust comparative CI, (4) resume provider/executor packages. Avoid cosmetic fragmentation. No new behavior changes as part of formatting.
