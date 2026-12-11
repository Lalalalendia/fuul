# BROWSER-01 — isolated Playwright Rust evaluation

Status: candidate; no production adoption or parity claim. The existing ChromeDriver implementation and frozen Python reference are unchanged.

- Candidate: playwright-rs 0.22.0 (Playwright driver 1.65.2). FUUL Python reference is 1.57.0. Compare the language binding and driver-version delta separately in BROWSER-02.
- The standalone crate is outside the production workspace. Initial CI generates and archives a candidate lockfile and dependency tree; review and commit one lockfile and rerun before acceptance. No main workspace dependency change.
- Real local Chromium tests on Windows and Linux: navigation/HTTP status, delayed DOM, iframe, tab closure, persistent cookie/localStorage and separate-profile isolation, CDP attachment to an owned disposable Chromium, rejection of a synthetic denial/verification page even if it has a content-like element.
- The fixture uses only loopback URLs. No real sites, user profiles, credentials, publication, challenge solving, anti-detection patches or access-control circumvention.
- A successful probe is capability evidence only. It does not show FUUL source-parser parity, real-site availability, correctness of old profile migration, resource usage, cancellation parity, security review of dependencies or installer readiness.
- Next: BROWSER-02 compare actual frozen Python calls against the candidate on common controlled fixtures, including explicit blocked/timeout/cancel outcomes. Review API gaps (especially Locator::evaluate waiting), process ownership and dependency/packaging footprint. No removal of ChromeDriver or change in production routing until accepted.
