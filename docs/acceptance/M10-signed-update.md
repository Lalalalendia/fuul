# M10A — signed FUUL update candidate

Status: implemented candidate; CI NOT RUN. New FEATURE, not a Python-parity increment.

## Reuse and decisions

Owner approved starting M10 in parallel with GUI work. Read-only reference: Akula @ 958c8575bdcbfde1273b9b09aae3ed41b620b7d9, native/src/updater/release.rs, release/signed_candidate.rs, download_guard.rs, mod.rs, docs/release/AKULA-VERSIONING-01.md and AKULA-LINUX-ROLLBACK-LAB-01.md. Follow the signed-manifest-before-metadata, sealed candidate, bounded download and explicit activation HOLD contracts. Akula's public Windows beta does not establish automatic NSIS crash rollback; do not claim otherwise. Akula's existing transaction reference is rar2 @ 32a803e67244836d2794f9bbbdf9b24deab63d7e, crates/chaptera-update-engine and chaptera-update-orchestrator. Reuse/adapt their journal, retained predecessor, stable OS lock and health gate in M10B after verifying the FUUL installed layout. Do not copy their product identity or trust root.

M10A uses the already pinned ring 0.17.14 and SHA-256 0.10.8, serde and zip 2.4.2 from the current FUUL lock. This is a separate FUUL Ed25519 wire contract, NOT Akula Minisign compatibility. No new dependency versions. The current native desktop is still under development; no existing FUUL release or installer is assumed.

## Signed wire contract

- Fixed discovery URL https://github.com/Lalalalendia/fuul/releases/latest/download/latest.json and detached latest.json.sig. Signature is raw 64-byte Ed25519 over ASCII domain FUUL-MANIFEST-V1 followed by NUL and the exact JSON bytes. Authenticate before JSON decoding; strict typed fields reject unknown and duplicate keys.
- Schema 1, product FUUL, channel stable, canonical three-part stable numeric version, exact lower-case source commit SHA and Cargo.lock SHA-256, one or both platform artifacts. Every present artifact is checked. Platform keys windows-x64 and linux-x64. Asset name FUUL-<version>-<platform>.zip; canonical asset URL derived solely from verified metadata and the fixed FUUL release origin. No arbitrary signed URL. Refuse absent native platform.
- Version cannot fall below max(installed, trusted floor); an equal version returns no offer. Caller-supplied floor is NOT yet an independently durable rollback witness. Persistent floor and rotation/revocation remain M10B/M10D.
- Raw 64-byte independent archive signature: Ed25519 over ASCII domain FUUL-PACKAGE-V1 followed by NUL, then canonical version, filename, decimal byte count and lowercase SHA-256, each followed by LF. Compute and compare actual byte count and SHA-256 of archive before accepting. A different file, wrong key or wrong signature is rejected. Signed manifest separately binds every installed file path/size/hash/executable flag.
- Fixed bounds: manifest 512 KiB, raw signatures 64 B, compressed archive 512 MiB, expanded tree 1 GiB and 4096 files. Download into bounded in-memory buffer; a production large-package disk stream is a future improvement. HTTPS only; bounded GitHub release redirects; no credentials or externally supplied URLs. Existing ring implementation performs all signature checks.
- No production publisher key is provisioned. The public check/download entrypoints stop before networking while HOLD. Never add a test key or Akula key to the release root. Test keys generated ephemerally in memory.
- Only a sealed verified package reaches extraction. File-only ZIP, complete signed list, strict portable ASCII paths, case-insensitive collision and file/parent collision checks, no symlinks or special files, bounded expansion, exact per-file digest, create-new files and sync. Stage in a new child of a caller-owned private directory; failed stage retained and never promoted. No installed-file rename, process launch or working data writes. Cooperative private-directory model only, not a defense against arbitrary same-user filesystem races.

## Acceptance

Run on Windows and Linux with the normal Rust reusable core, repository rules and backup policy gates. Tests generate real independent ephemeral keys, sign manifests and archives, stage a multi-file package beside an old executable and user-data sentinel, verify old data and files byte-for-byte, refuse existing stage, wrong key, same-size archive tampering, truncated archive, unknown/duplicate metadata, wrong product/version/platform, rollback floor, unsafe paths and unsigned/mismatched archive entries. Network is deliberately not contacted in ordinary CI. The strict body budget helper is tested locally. CI must demonstrate success; a committed test is not a PASS.

## Next M10 vertical packages

1. M10B: actual two distinct executable generations; adapt retained-tree journal and OS lock from rar2, startup recovery, real child health and failed startup rollback. Separately bind protected install root and keep profile/SQLite outside installed binaries. Test process interruption. No production activation until evidence.
2. M10C: FUUL UI check/download/progress/explicit restart, copied trusted launcher outside running tree, startup backup and generation-bound first-render acknowledgement. Check cancellation, concurrent launch and preserve data on failed migration.
3. M10D: own publisher key ceremony, protected manual signing workflow, immutable version/tag, both signatures, exact bundle provenance and independent two-version Windows installation. Persist trusted rollback floor/key policy; key rotation/revocation and release distribution review. Only owner-reviewed activation can enable the public release channel. No auto-publication on push.

This candidate does not yet update an installed FUUL. No publisher secret, releases, GitHub environment settings or running users' files are changed.
