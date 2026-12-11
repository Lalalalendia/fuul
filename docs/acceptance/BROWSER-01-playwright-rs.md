# BROWSER-01 — isolated Playwright Rust evaluation

Status: candidate; no production adoption or parity claim. The existing ChromeDriver implementation and frozen Python reference are unchanged.

- Candidate: playwright-rs 0.22.0 (Playwright driver 1.65.2). FUUL Python reference is 1.57.0. Compare the language binding and driver-version delta separately in BROWSER-02.
- The standalone crate is outside the production workspace. Initial CI generates and archives a candidate lockfile and dependency tree; review and commit one lockfile and rerun before acceptance. No main workspace dependency change.
- Real local Chromium tests on Windows and Linux: navigation/HTTP status, delayed DOM, iframe, tab closure, persistent cookie/localStorage and separate-profile isolation, CDP attachment to an owned disposable Chromium, rejection of a synthetic denial/verification page even if it has a content-like element.
- The fixture uses only loopback URLs. No real sites, user profiles, credentials, publication, challenge solving, anti-detection patches or access-control circumvention.
- A successful probe is capability evidence only. It does not show FUUL source-parser parity, real-site availability, correctness of old profile migration, resource usage, cancellation parity, security review of dependencies or installer readiness.
- Next: BROWSER-02 compare actual frozen Python calls against the candidate on common controlled fixtures, including explicit blocked/timeout/cancel outcomes. Review API gaps (especially Locator::evaluate waiting), process ownership and dependency/packaging footprint. No removal of ChromeDriver or change in production routing until accepted.

## First observed run and follow-up

[CI 48882387368](https://github.com/Lalalalendia/fuul/actions/runs/48882387368): Windows passed all three probe groups; Ubuntu passed navigation/frame/delayed DOM/denial/tab lifecycle and profile persistence/isolation, but the separately launched bundled Chromium exited before exposing CDP. Repository rules passed. Root cause was not observable because stderr was discarded; no claim of CDP parity on Linux yet.

The Linux and Windows artifacts contain identical Cargo.lock bytes (43,724 bytes, SHA-256 0193957f0b0ba47a6020c85f39e98f8475974ccb137e286dd0729570cb9c143b, 184 package entries including the probe). Both resolved playwright-rs 0.22.0, tokio 1.54.1 and tempfile 3.27.0. Lockfile is not yet committed; the next workflow prints the generated lock on Linux to enable exact retrieval and review, not a production dependency approval.

The follow-up captures child exit status and bounded stderr. The gated Linux CDP test explicitly uses the runner-installed Google Chrome, reflecting FUUL's installed-Chrome use case; Windows keeps the previously successful bundled Chromium. This is a declared change of test configuration, not a fix proved for bundled Chromium. The separate Linux bundled-Chromium diagnostic remains visible and non-gating; its failure must be tracked separately. No sandbox-disabling flags, external site access, or working profiles. The final acceptance requires a reviewed committed lockfile and successful gated checks on both OSes.

## Follow-up evidence and differential candidate

[CI 48883497835](https://github.com/Lalalalendia/fuul/actions/runs/48883497835) passed the gated Windows and Linux probes and Repository rules. Linux system Chrome 158.0.8127.88 accepted CDP; separate direct bundled Chromium 159.0.8154.6 failed with "No usable sandbox!" (SIGABRT). Do not reinterpret the continued-on-error diagnostic step as PASS. The installed browser is the supported configuration in this experiment; no new sandbox-disabling launch flag was added.

Lockfile captured verbatim from successful Linux build log: 43,724 bytes, 184 entries. CI checks the observed SHA-256 and builds --locked on both platforms. This fixes repeatability, not the security or redistribution review.

BROWSER-02 first differential slice: compare Python 1.57.0 (FUUL dependency baseline) and Python 1.65.2 (candidate driver version) against Rust 0.22.0 using the same installed Chrome per runner, sandbox enabled, independent temporary profiles, identical loopback fixtures, and 14 observations per comparison. Check successful/late/empty content, synthetic verification refusal, HTTP 403/429/503, redirects, frame text, typed Unicode evaluation, timeout, closed-page state and observed user agent. Both bindings must match fixed expected fixture outcomes, not merely each other. No production parser policies, access-control circumvention or live-site acceptance are included. Current comparison is of client API behavior, not full execution of frozen FUUL source code. CI pending.

## Differential results and form-action extension

[CI 48884436285](https://github.com/Lalalalendia/fuul/actions/runs/48884436285): Linux passed 14/14 observations with Python 1.57.0 and 14/14 with Python 1.65.2. Windows stopped at the Cargo.lock byte checksum before build or browser tests; no Windows comparison result. Repository rules passed. Explicit LF checkout for the isolated lockfile is added to prevent Git's platform-specific newline conversion; verify the exact same SHA-256 on both systems rather than weakening the check. The diagnosis is consistent with the checkout settings but must be confirmed by CI.

The next comparison adds ten local form/editor observations for operations used by Rulate and Boosty: Unicode fill/readback, check/uncheck, select/readback, keyboard text insertion into contenteditable, frame input, local action receipt, delayed locator evaluation after explicit wait, missing control timeout, and exactly one local action. The existing two-version comparison expands to 24 observations per version/OS (96 total when all lanes run). The late locator test deliberately composes an explicit wait with evaluate to account for the upstream 0.22.0 API gap; it does not prove that the unmodified Locator::evaluate auto-waits. Tests are local-only with temporary profiles and no remote submission. This is a preparatory slice for BROWSER-03, not an integrated or accepted production adapter. CI pending.

## BROWSER-03 first integration boundary

[CI 48887519441](https://github.com/Lalalalendia/fuul/actions/runs/48887519441) passed all 96 differential observations (24 x two Python versions x two OSes), lock checksum, gated Chromium checks and repository rules. Direct bundled Chromium on Ubuntu still fails its separate sandbox diagnostic. Windows timeout fixtures emitted connection-aborted logs without failing assertions.

The production application-core pins Tokio 1.48.0; playwright-rs requires >=1.52 in the same major series. A separate Rust browser worker avoids updating the production workspace and avoids a new Python/TypeScript runtime for application code. This is a candidate process boundary, not a final decision to prohibit in-process integration. The candidate uses the existing resolved serde_json 1.0.157 as a direct dependency; no new lockfile package/version. CI verifies the raw checked-out lockfile against the committed Git blob and builds --locked.

The worker and Rust client communicate over private child stdin/stdout with protocol/version handshake, increasing request IDs, bounded lines/timeouts, typed JSON receipts, no automatic retries, and confirmed close/child exit. An unconfirmed operation poisons the connection. The worker starts an installed Chrome with sandbox enabled and a disposable profile only. Scope is strictly loopback fixture routes and fixed local controls; no arbitrary scripts, external pages, account access, or real publication. Negative observations reject denied/verification content, unapproved paths, stale form access, a nonempty editor, duplicate local prepare, and unknown operations. The client probe drives the actual child transport with 19 requests and clean shutdown. CI pending.

Open integration work: production-side transport abstraction and existing RulatePage/BoostyPage adapters; legacy profile ownership, cancellation/process-tree recovery, actual source parser policies and authorized/manual access handling; dependency/security review and packaging. Do not switch production routing or delete ChromeDriver based on this fixture-only package.

## Application-core transport integration

[CI 48893333954](https://github.com/Lalalalendia/fuul/actions/runs/48893333954) passed Windows/Linux, 96 differential observations and 38 worker command responses, with confirmed shutdown. The Linux direct bundled-browser sandbox diagnostic still fails outside the gating configuration. Repository rules passed.

The Rust worker client now lives in application-core and uses the existing std/serde_json stack, no Cargo manifest or lock changes in the production workspace. A trusted selected child executable communicates over private stdio; framing and queues are bounded, replies have matching IDs, unconfirmed operations poison the connection, and close requires both a positive receipt and successful child exit. EOF permits graceful cleanup; forced stopping is restricted to the owned child and does not prove process-tree cleanup. The earlier standalone client is removed; CI exercises the actual core client through a probe binary, with 22 fixed fixture requests per OS plus wire-level negative tests. The worker rechecks verification title and invalidates prior read scope after rejected navigation. No new external browser automation, production profiles, remote submission or changes to existing ChromeDriver routes.

This is the actual application-core transport candidate, not yet the RulatePage/BoostyPage implementation or real source-parser replacement. Remaining: scoped adapter operations, source readiness rules, exclusive profile ownership and process-tree recovery, installer/security review and authorized site acceptance. CI pending.
