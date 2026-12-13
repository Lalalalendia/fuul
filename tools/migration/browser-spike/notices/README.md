# Supplemental upstream notices

Cargo's registry archives lacked discoverable standalone notice files for these exact versions in CI 48977400647. Preserve the upstream texts without editing them:

- playwright-rs 0.22.0 and playwright-rs-macros 0.1.2: [LICENSE at upstream v0.22.0](https://github.com/padamson/playwright-rust/blob/v0.22.0/LICENSE), Git blob cc8db5128bc8ac7a738c74c57471dfa6bb701f81. The macro crate's Cargo.toml at that tag declares version 0.1.2 and inherits the workspace license. Both packages declare Apache-2.0.
- r-efi 7.2.0: [AUTHORS at upstream v7.2.0](https://github.com/r-efi/r-efi/blob/v7.2.0/AUTHORS), Git blob d4a0956a0facf1a4ea7f8df94b0910c0a983fc68. The upstream README expressly points to AUTHORS for licensing details; Cargo.toml declares MIT OR Apache-2.0 OR LGPL-2.1-or-later.

These supply the missing notice material; they do not constitute a complete release license review or a determination that every crate in the broad inventory is linked into the Windows binaries.
