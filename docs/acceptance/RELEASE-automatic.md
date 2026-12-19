# FUUL: protected automatic release

The owner approved an Akula-style signing pipeline on 2026-12-19. The
existing Ed25519 pin is unchanged. The encrypted private key and its
password are stored separately as **environment secrets**, never in Git,
PR jobs, workflow inputs, chat, logs or release archives.

## One-time owner setup

1. In GitHub repository Settings → Environments create `fuul-release`.
   Restrict deployments to selected branch `main` (not tags or other
   branches). Configure required reviewers and prevent self-review if a
   second trusted reviewer exists; restrict repository/workflow write
   permissions. Enable GitHub immutable releases in repository settings.
   Do not use repository-wide secrets as a substitute.
2. Add environment secret `FUUL_PUBLISHER_PRIVATE_KEY`: exact encrypted
   contents of `~/.fuul-signing/fuul-publisher.pem`. Add environment secret
   `FUUL_PUBLISHER_KEY_PASSWORD`: the matching passphrase. Keep the
   local encrypted key and a secure backup.
3. Create a fine-grained personal access token limited to this repository
   with **Administration: Read-only**, no write permissions (Metadata read
   is automatic). Store it only as environment secret
   `FUUL_RELEASE_SETTINGS_TOKEN`. GitHub's automatic token cannot read
   the immutable-release setting. The additional token is passed only
   to GET /repos/Lalalalendia/fuul/immutable-releases; publication still
   uses the short-lived job GITHUB_TOKEN with Contents write.
4. With locally installed authenticated GitHub CLI, these secrets may be
   entered without printing their values:

   ```bash
   gh secret set FUUL_PUBLISHER_PRIVATE_KEY --env fuul-release --repo Lalalalendia/fuul < "$HOME/.fuul-signing/fuul-publisher.pem"
   gh secret set FUUL_PUBLISHER_KEY_PASSWORD --env fuul-release --repo Lalalalendia/fuul
   gh secret set FUUL_RELEASE_SETTINGS_TOKEN --env fuul-release --repo Lalalalendia/fuul
   ```

## Release procedure

Run **M10J1 combined native release candidate** manually on `main`
after merging the reviewed code. Set `version` to the new stable version,
`previous` to the actual latest stable version (0.0.0 for the first
release), and select `publish_release`. No production jobs run for PRs,
other branches, or an ordinary candidate. Required native main CI
(Repository rules, Rust reusable core, M10 signed updater transaction,
M06 backup policy, M04 parity laboratory) must have succeeded at the exact
main SHA. If absent, run the corresponding workflow or ensure the
main-push job executes; do not copy status from another commit. The frozen
Python baseline must pass or the owner must explicitly select
`accept_known_legacy_failure`: this accepts only the one known Windows
initial SQLite restore WinError 5, with exact failed job/step and a
run/attempt-bound uploaded evidence artifact (JUnit, test log, summary
and independent closed/open-connection restore diagnostic). The job-log
download endpoint is no longer a release prerequisite. It is not marked
successful, and any different failure blocks. Release tooling changes
also trigger the required main CI workflows.

Both native build and runtime-verification jobs and owner-input must succeed.
The protected signing job decrypts the owner PEM in a private ephemeral
runner directory, uses the committed pin and signs the existing ZIP bytes
and shared manifest. No repacking. A separate public-key-only job verifies
every signature and byte. The protected publishing job rechecks exact main,
CI, previous release, immutable setting and tag, creates an absent exact
tag without force, creates a draft, downloads and verifies all six assets,
and promotes only that reviewed draft. After publication it checks the
immutable/latest status and actual downloaded bytes. Two protected jobs can
require two approvals. Concurrent promotion is serialized. No overwrite,
automatic retry or tag reassignment; a failed draft or public check needs
operator inspection. Local owner signing remains an offline alternative.

The updater only accepts this project's pinned Ed25519 key. No CI fixture
signature becomes production authority. Schema-compatible next-launch
portable activation is supported; writable migration rollback and actual
two-generation acceptance remain distinct. The pipeline is not permission
to ignore those open requirements or merge main automatically.
