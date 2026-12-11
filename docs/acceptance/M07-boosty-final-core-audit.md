# Boosty M07 completion inventory — candidate, not operational acceptance

Frozen Python baseline: 1d137e2da8e8ede685e4194e6a45670ecd29a3a5. This inventory records the current candidate boundaries without changing global registry stages or claiming S7.

| Original responsibility | Rust candidate / acceptance | Remaining gate |
|---|---|---|
| builder, ready_text, service | #97, #103, #108 whole-chapter plans, snapshot fallback and settings | unusual HTML, real profile verification |
| repository, manager | #97, #104, #105, #108 claims, recovery, links, coverage and metadata | review historical data and behavior differences |
| file_import, txt_export, export | #105–107 ready file import, ledger and TXT batch | M08 document picker, boundary/conflict dialogs |
| browser | #98–102 protocol, Chromium, profile, calendar and tags | reviewed live DOM selectors, login, exact receipt; paid one-time modes not implemented |
| worker, controller | #109–110 scoped worker and UI-facing dispatch | #110 final CI; M08 shared activity gating and application shutdown |
| diagnostics | this package per-run JSONL and all-selected date admission | detailed DOM stage diagnostics and actual GUI log-folder action |
| ui, manager_ui, quick_ui, txt_export_ui | existing native API, Python unchanged | M08 real native windows and representative GUI interaction |
| new account setup | existing account row/profile binding | explicit safe first-profile creation and account onboarding |
| original registry BOOSTY-001/002/003 | candidate unit/contract/SQLite/selected text parity | formal scenario-to-test mapping, L5/L6/L9, S6/S7 remain open |

Original controller checks every selected schedule before beginning the queue. Restore that admission gate using metadata only and strict minute-precision future dates; no claims, body reads or browser launch when any selected date is invalid. The existing per-post date and CAS checks remain mandatory because time or local data can change after the batch check.

The original diagnostics are per-run JSONL under the database parent's logs/boosty directory. Native worker now creates an exclusive new journal before dispatch; records only typed IDs/counts/state/UTC time, never arbitrary exception strings, URLs, credentials, chapter body, selectors or profile paths. Initial journal creation failure aborts before remote action. Subsequent logging failure is surfaced as a separate warning and never changes the real publication result or triggers retry. SQLite remains the durable claim/receipt authority. A crash may leave an incomplete JSONL run; absence of a terminal event is not evidence that no post was sent. No automatic recovery or deletion of journals. This is operation-level diagnostics, not the complete Python per-DOM-step trace.

New coverage: one storage test for all-selected date rejection and two journal tests for uniqueness, metadata/secret exclusion and unresolved receipt reporting. CI pending. No new dependencies, migrations, Python changes or live actions. Before M08, close new-profile onboarding and document unresolved parity/safety decisions. No claim of full M07 or Boosty release acceptance.
