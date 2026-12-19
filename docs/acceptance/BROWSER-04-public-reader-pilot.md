# BROWSER-04: public reader pilot

Status: candidate, pending Windows/Linux CI. Do not switch default runtime.

## Run locally

Requires installed Google Chrome and Rust 1.100.1. From repository root:

    cargo +1.100.1 build --locked --manifest-path tools/migration/browser-spike/Cargo.toml
    cargo +1.100.1 build --locked --manifest-path rust/Cargo.toml -p fuul-application-core --bin playwright_read_chapter

Run the core CLI with the exact built worker executable and one authorized public chapter URL, followed by --allow-public-read. On Windows append .exe to both binary paths.

    rust/target/debug/playwright_read_chapter tools/migration/browser-spike/target/debug/fuul-browser-spike "<authorized public chapter URL>" --allow-public-read

Output is a JSON preview with title, text, warning and status. No database or existing profile is opened. Do not use this command for bulk acquisition, login, circumventing access restrictions or protected material. If access is refused or verification appears, the result is unavailable and the program stops without retrying. One normal navigation per physical page, at most two pages for a validated Shuba continuation. No challenge-solving or access-control fallback.

## Acceptance

- CI must pass all prior browser/source/profile and publication-preparation tests, the actual reader pilot loopback tests, reusable core, storage and repository rules.
- Operator manually selects authorized representative public chapters for each source and verifies visible browser behavior, chapter identity, text and completeness against a normal browser and existing FUUL. Record status, warnings, equality and differences; do not record cookies, account credentials or protected text.
- Profile ownership, driver distribution/licensing, cancellation, process-tree cleanup, real source URL variants, full source catalogue/collection and real Rulate/Boosty DOM acceptance remain blockers to default runtime migration.
- Keep the existing browser backend until explicit cutover criteria are satisfied. This is a preview, not a released GUI feature.

## Portable acceptance artifact

Once the Windows CI job succeeds, use its fuul-reader-pilot-windows-x64 artifact instead of installing build tools. It contains the exact tested debug binaries, their matched Playwright driver and Node.js runtime, build provenance, licenses/inventory, SHA-256 manifest and run-reader.ps1. Read the included README. Run -VerifyOnly first, then -Url with one authorized public chapter and explicit confirmation. The package is unsigned and for internal acceptance only. It requires installed Chrome and remains subject to license/security review; it is not the final installer or a proof of real-site compatibility. Do not replace working FUUL files.

The first packaging run (48976260178) failed its relocation path assertion after all functional tests passed. No portable artifact was uploaded. The revised gate compares actual file identity and hashes, records both paths, and refuses an invalid driver override. The launcher also rejects unexpected files. Await successful package evidence before internal manual acceptance.

CI 48977400647 confirmed the relocated driver and full pilot with all 600 staged files verified. Publication of the internal artifact was blocked solely by a malformed launcher script; the full launcher and early syntax gate are corrected in the next commit. Supplemental upstream notice texts are pinned for the three identified gaps. No artifact yet and no claim of release clearance.
