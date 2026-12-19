# FUUL Playwright public-reader pilot — Windows x64

Unsigned **internal acceptance candidate**, not an installer or a replacement for FUUL. This archive contains the exact debug reader and worker binaries tested by CI, Node.js 26.13.1, Playwright driver 1.65.2, dependency/license inventory, build provenance and SHA-256 manifest. The installed Google Chrome and normal Windows runtime prerequisites remain required. No Python, Rust toolchain, npm or ChromeDriver installation is required to run this package. The driver is not embedded inside the EXEs.

Extract all files into a new folder. Do not copy into an existing FUUL installation or change its settings.

From PowerShell inside the extracted folder:

    .\run-reader.ps1 -VerifyOnly

For a single authorized publicly readable first-page chapter:

    .\run-reader.ps1 -Url "<authorized public chapter URL>"

The wrapper verifies the file hashes and asks for explicit confirmation. It sets the absolute packaged driver directory, clears alternative driver/runtime overrides, and invokes the pilot. Do not disable your system's script execution or security policy. If the script is prohibited, use an approved PowerShell environment or wait for a reviewed signed installer.

The preview does not open your saved accounts, write to SQLite or perform publication. Explicit access denial or verification stops the pilot without retrying. Only the supported three exact origins and URL shapes are admitted. No bulk collection. The JSON preview can contain public chapter text; do not send private or protected content as diagnostics.

The CI package is not Authenticode-signed. Hashes detect corruption and inconsistency, not publisher authenticity. The license inventory is deliberately over-inclusive, not a finished legal review or an exact SBOM. Do not publish, install for other users, or deploy as the default browser runtime until license/security/release gates have been reviewed.

Record for each permitted test: source, whether the page opened, result status, title/text completeness, equality against a normal browser and original FUUL, and any refusal or error. Do not include passwords, cookies or protected chapter contents.

Keep the extracted package directory unchanged. The verifier rejects unlisted files, altered hashes, duplicate manifest entries and reparse points. Put any personal notes or output in a different directory.
