# FUUL M10 release and desktop integration

Status: offline candidate tools; NOT an approved production release. The compiled FUUL publisher key is unset. No public release is created or published by this change.

## Offline signing contract

Use an independently reviewed build from a pinned, accepted commit. A release must package the native GUI, Rust bridge, trusted updater/launcher, Qt runtime and any approved browser sidecar/driver as one product generation. User databases, translations, profiles, credentials and settings belong outside the installed binaries. Review actual bundle inventory, provenance, dependency licenses and platform compatibility. No use of the temporary fixture signing key for a real release.

Owner creates an independent Ed25519 keypair on a trusted signing machine (not in Git and not in ChatGPT). Preserve private key in owner-controlled encrypted storage with a recovery policy. Example commands to be executed by the owner, not CI for a production key:

    openssl genpkey -algorithm ED25519 -aes-256-cbc -out /private/fuul-publisher.pem
    openssl pkey -in /private/fuul-publisher.pem -pubout -out /private/fuul-public.pem

The public key and its fingerprint must be independently reviewed before pinning the raw 32-byte Ed25519 key in FUUL. Never reuse Akula keys. The offline tool expects OpenSSL 3.x, Python 3.13, an explicit reviewed bundle and an empty output destination outside it:

    python tools/migration/update/prepare_release.py --bundle <reviewed_bundle> --out <new_release_dir> --private-key <private_pem> --public-key <independently_reviewed_public_pem> --platform windows-x64 --version 0.2.0 --previous 0.1.0 --commit <exact_checkout_sha>

The version numbers are examples, not an authorized tag. The signer may prompt locally for a password. Do not pass passwords on command lines, log secrets, or upload private keys. The tool creates exactly four assets (ZIP, ZIP.sig, latest.json, latest.json.sig), not a GitHub Release. If packaging stops, do not publish partial output; inspect and use a new directory. It supports a single platform per invocation; combined multi-platform manifest and publication policy require a separately reviewed extension. Do not overwrite an existing version/tag. A signature is not an Authenticode certificate.

Export the independently reviewed raw public key for the verifier using the final 32 bytes of standard Ed25519 SubjectPublicKeyInfo DER after checking its exact 12-byte prefix 302a300506032b6570032100. The packager's public_der() validates this format. The verifier is built with:

    cargo +1.100.1 build --manifest-path rust/Cargo.toml --locked -p fuul-application-core --bin fuul_update_verify

    fuul_update_verify --offline-preview <release_dir> <public_key_raw> 0.1.0 0.1.0 <existing_disposable_stage_parent>

The Rust CLI verifies exact signatures/size/digests, stages to a new child and reports a receipt. It cannot authorize production installation with a caller-provided key. Use no working profile.

## Native Qt contract (M08 and M10 integration)

Reviewed M08 #130 head e380f96999ea8b89af451513475933a59f5915cb: desktop/qt/main.cpp opens the GUI with absolute backend/database; window.h owns QProcess and a QTimer; Rust src/bin/desktop_read_bridge.rs processes JSONL. It is not yet a final installed product.

Keep the original Python-layout equivalence. Add an update entry in the existing application settings/help area only after reviewing the original layout; no redesign of book/project tables. Rust UpdateController owns state and verified offer/package, not Qt. Run async transport on a dedicated Rust worker runtime. Expose status snapshots (Idle/Checking/Latest/Available/Downloading/Cancelling/Cancelled/Ready/PackageClaimed/Failed) and fixed check/download/cancel/discard requests through the local bridge. A ready package must remain in Rust; never serialize raw package or permit arbitrary path/URL from Qt. Display update size, version and byte progress. Explicit consent before closing application. Channel unavailable means unavailable, not "latest version".

Install authority needs a stable launcher outside current/, separate trusted root and lock, bounded handoff, joined database/translation/browser workers, verified startup backup and recovery policy. Start the new generation under the supervisor and confirm only after its identity-bound first GUI frame and successful data startup. On failure stop the owned child, restore retained generation and restore data if migration changed it. Do not delete the previous version before proof. Keep production apply disabled until all real installed two-version checks pass. No automatic publication on PR/main push. Protected release environment and immutable tag/version checks, independently held publisher key and signed package provenance remain required before activation.

## CI evidence

M10 matrix runs disposable signing with OpenSSL; consumes it using the actual Rust verifier and real native executable update transaction. It tests failure conditions and source/lock identity. This is not a real FUUL installer, publisher approval or OS signing.

## M10E separate presentation boundary

Candidate process: fuul_update_bridge --stdio. Requests are one UTF-8 JSON object per LF-terminated line, with exactly protocol (1), positive monotonically increasing id (max 2147483647), and op (status/check/download/cancel/discard/close). Replies use the same id, protocol, ok, closed, current_version, channel_ready, install_supported, status object and error (string or null). Check/download may return an accepted in-progress status; poll status until a terminal state. An accepted command is not an installation receipt. Unknown fields/commands, invalid frames or stale IDs terminate the process. No caller-supplied release URL, key, version or path, no serialized package, no install/claim RPC. EOF and close cancel/drop in-flight work. The Qt candidate is built independently in desktop/updater-qt; integrate with the main window only after M08 acceptance. No installation action is enabled in the dialog.

## M10I1: independent publisher proof of possession

The source pin remains None. Do not generate the owner key in CI or ChatGPT, and do not send private PEM files or passphrases to either. Generate the dedicated encrypted Ed25519 key locally using the earlier commands and keep an independently recoverable encrypted backup. Share only the public PEM and its SHA-256 fingerprint of the raw 32-byte public key, authenticated through a separate channel. The reviewer keeps the original random challenge; the owner signs a copy locally. The proof is domain-separated and binds the repository, product, public-key fingerprint and random nonce. A proof of possession alone does not establish identity or authorization.

Run from the checkout, with every ceremony file outside it (example paths; Windows users can substitute absolute local paths):

    python tools/migration/update/publisher_ceremony.py challenge --public-key /private/fuul-public.pem --challenge /private/fuul.challenge
    python tools/migration/update/publisher_ceremony.py prove --public-key /private/fuul-public.pem --private-key /private/fuul-publisher.pem --challenge /private/fuul.challenge --proof /private/fuul.proof
    python tools/migration/update/publisher_ceremony.py review --public-key /private/fuul-public.pem --challenge /private/fuul.challenge --proof /private/fuul.proof --expected-fingerprint <independently-confirmed-sha256>

The review emits public information only, including a candidate Rust literal; it never edits source, provisions trust or approves publication. A separate owner-approved PR must pin the reviewed public key, adjust the inactive-channel acceptance expectations and be reviewed before any activation. For future pinned signing, add --require-pinned-publisher --publisher-fingerprint <independently-confirmed-sha256> to prepare_release.py. It checks the literal public key in the exact committed Rust trust source, not a local uncommitted edit, remote metadata or environment variable. It refuses to generate assets while the pin is None, or if the key/fingerprint differs. This gate is not proof that the full product is ready or that the build is authentic; existing bundle review and provenance requirements still apply. The original fixture/offline mode remains separate and never claims publisher authority.

CI exercises only ephemeral keys: correct proof, incorrect key, fingerprint mismatch, reused proof on a fresh challenge, modified signature, no overwrite and refusal of the unprovisioned pinned-signing mode. No key is created for the real owner in CI, no release is published, and the production channel stays inactive.

## M10J1: one manifest for both native platforms

Single-platform --bundle/--platform remains available for isolated fixture verification. For a combined release, supply both independent, reviewed bundles using:

    python tools/migration/update/prepare_release.py --windows-bundle <windows_dir> --linux-bundle <linux_dir> --out <new_release_dir> --private-key <private_pem> --public-key <public_pem> --version 0.2.0 --previous 0.1.0 --commit <exact_checkout_sha>

This produces exactly six files: latest.json, latest.json.sig, FUUL-0.2.0-windows-x64.zip and its .sig, FUUL-0.2.0-linux-x64.zip and its .sig. Both artifacts share one stable version, source commit, Cargo.lock hash, and publisher key. Both independent package signatures must succeed before the manifest is signed. Input bundles cannot overlap, lack their correct platform entrypoint, or overwrite an output. Pinned-publisher mode now requires both supported platforms. Failed output is never a release; do not reuse it. These commands do not publish or activate anything.

The new M10J1 read-only Actions workflow compiles actual release-profile Rust bridge/verifier binaries and actual Release Qt GUI on Windows 2022 and Ubuntu 24.04, with the same candidate version and exact checkout. Windows deploys Qt DLLs/plugins; Linux uses system Qt, and Windows system compiler runtime is still a prerequisite. Temporary tar transport preserves executable bits and includes checked build receipts; the combined job checks both identities and archive digests before signing using an ephemeral Ed25519 key outside the checkout. Both native verification jobs independently consume the same signed manifest, stage their own package with the actual Rust verifier and exercise the staged bridge's version/closed-authority protocol. No private key or user data is uploaded; the disposable candidate archives, verifier and public key have three-day Actions retention and are NOT distributable releases. A separate fast fixture check tests the six-asset contract with an explicitly synthetic foreign payload; it is not native cross-platform evidence. No production launcher distribution, OS signing, protected publication or active publisher pin yet.

## M10J2a: all-asset review and owner-operated draft gate

M10J1 run 49043165466 passed both native builds, the combined signing job and both native verifier jobs. The M08 Linux installed probe failed before the next live admission; its captured stderr was lost. Keep the existing success criteria and add private spooled process diagnostics, a distinct 180-second signed-tree confirmation budget, and a clean-reader exit race check. The observed root cause is not yet established. No retries conceal a failed test.

Before preparing any draft, review the entire combined release with:

    python tools/migration/update/review_release.py --release <six_asset_dir> --version <version> --previous <previous> --commit <accepted_commit> --publisher-fingerprint <reviewed_raw_key_sha256>

The review authenticates exact manifest bytes before parsing, validates both signed inventories, independently verifies both package signatures and ZIP/file SHA-256 values, rejects extra/missing assets, and checks checkout/Cargo.lock identity. The fixture-public-key mode is CI-only and cannot authorize a draft. The compiled publisher remains unset, so production review currently fails closed.

After owner approval and separate production readiness review, use draft_release.py with the same arguments. Default mode is offline and performs no GitHub action. To create a DRAFT only, an owner using a trusted local checkout and authenticated GitHub CLI must add both --create-draft and --confirm-tag v<version>. Remote main must exactly match the reviewed commit, the pre-existing remote tag must point to it, and stable history must agree with the previous version (0.0.0 for the first stable release). No existing release or draft can be overwritten, and the script cannot create a tag or promote a release. It snapshots and validates all six assets before network writes, downloads the newly created draft assets again and compares every size and digest. On failure leave the draft for manual inspection; never clobber, delete or retry automatically. No GitHub token/private key is accepted as an argument or written to files. CI tests only ephemeral signatures and local policy functions, and remains contents: read. Public promotion, protected release environment, final product readiness and key provisioning remain separate owner-controlled gates.

## M10J2b: final remote review before and after owner promotion

At c602d588 all seven workflows passed, including both M08 native installation jobs and the combined release review. The previous Linux failure did not recur; its original root cause remains unproved.

The owner-operated promotion_gate.py is deliberately read-only. It verifies the local six-asset set against the committed publisher pin, verifies that GitHub repository immutable releases are enabled, checks the exact main/tag commit and previous stable history, and admits exactly one remote draft. It checks all six uploaded asset IDs, lengths, and GitHub SHA-256 digests, downloads the assets, and checks their actual bytes. It repeats remote state checks after the download. No API mutation, tag creation, settings change, publication or implicit latest promotion is implemented.

    python tools/migration/update/promotion_gate.py --release <six_asset_dir> --version <version> --previous <previous> --commit <accepted_commit> --publisher-fingerprint <reviewed_raw_key_sha256>

Store the returned review_sha256 with the independent release review. This digest binds the release ID, six asset IDs and hashes, commit, version, previous version and publisher; it is not itself an approval or a signature. Before any manual publication, repeat with --expected-review-sha256 <approved_review_digest>. Require final product acceptance and owner authorization separately. In GitHub Settings > General > Releases the owner must enable release immutability, then publish the verified draft as the latest stable release only after acceptance. No other actor should change the draft, tag, settings or latest selection between review and publication. A preflight check cannot make a manual action atomic.

After manual publication, rerun with --published --expected-review-sha256 <approved_review_digest>. Require the same release and asset identities, exact downloaded bytes, immutable published release state and the expected latest stable release. A mismatch is HOLD; do not overwrite or automatically delete a public release. The review requires main still to equal the reviewed commit, so complete it before advancing main. Verify GitHub's immutable-release setting separately when provisioning; absence or insufficient API permission fails closed. See https://docs.github.com/en/code-security/concepts/supply-chain-security/immutable-releases and https://docs.github.com/en/rest/releases/releases.

CI tests these states with an explicitly mocked read-only remote: matching draft and immutable published state, wrong tag, disabled immutability, changed asset metadata, altered downloaded bytes, changed state during download, incorrect approval digest and latest release mismatch. No real release, protected environment or repository setting is created by CI. The publisher pin remains None; production readiness/owner authorization are still required.

## M10K1: production activation remains separate from the key pin

The final readiness audit in M10K-production-readiness.md records the actual disposable-versus-production boundary and the dependency-ordered remaining work. Even a subsequently pinned publisher key must not independently authorize network requests. trust.rs now has a separate disabled compile-time stable-channel switch and a common readiness predicate shared by public status, bridge status and transport. No environment variable or CLI request activates the channel. The production switch is not a substitute for the later installed-path acceptance. M10 unit tests cover every combination of key/platform/activation, and the actual launcher process rejects unmarked roots and unadmitted profiles without altering their data. No owner key, repository configuration or release is created.


## Portable updater and owner bootstrap

The owner may initialize the dedicated encrypted signing key with one local command (Python and OpenSSL installed; interactive local terminal):

    python tools/migration/update/publisher_ceremony.py init

The default directory is ~/.fuul-publisher; it must not exist and must be outside the checkout. Use --key-dir for another private directory. Keep an encrypted backup in owner-controlled storage. Only the public hex/fingerprint and public proof are shared for review. No private key or passphrase belongs in source, chat, release artifacts or logs. Continue with the independent challenge/prove/review above before pinning and activation. Candidate CI now accepts explicit version and previous-version dispatch inputs; its ephemeral signature remains test-only. Real publishing still uses the reviewed six-asset stable-signing and draft/promotion gates.

The portable path stages a signed new generation beside the executable and rechecks its signed inventory at the next launch. It obtains native profile exclusion and launches the real candidate Qt against the existing profile read-only before admitting the version. An unconfirmed invalid candidate does not overwrite the old executable; a missing confirmed newer generation fails closed rather than silently downgrading. This is a schema-compatible preflight, not automated database rollback after live writes. Keep the stable channel closed until two-generation installed acceptance, owner provisioning and release publication. The release key and channel flags have not been changed by this patch.
