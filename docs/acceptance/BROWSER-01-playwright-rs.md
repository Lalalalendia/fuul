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
