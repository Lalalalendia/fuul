# FUUL 0.2.0 — signing and stable update activation

Owner approved stable updater activation and supplied the public Ed25519 key.
The 64-byte signature of the fresh domain-separated challenge was verified
against the exact public key and message, independently of CI.

- Public key SHA-256 (raw 32 bytes): `9d148c67b874639a245e3effe5b264727c9e7b2020c0aca57af893f2f7ce8b2d`.
- Public key: `8eaa38e37b6276d93357fc488c3ca83e415f5968970f6ea85a22beb141e901ac`.
- Challenge nonce: `5ce2e5b91d1ea52705a137d81a00e99c598b9e7ac5b26f5c42682011037b333e`.
- Verified signature (base64): `F0ePU2n5CquHPwyR6f7txLHbRSNpERO1uO0KEo2SkcH+r23XH9tDCQXvD42O/xAGZGrRyg2XLmH1WXUWmdy8CA==`.

The owner keeps the encrypted private PEM and password outside Git and CI.
Ordinary developer/fixture builds remain closed to production network
updates. M10J1 builds the explicit `stable-updater` feature, verifies the
real bridge status, stages both platforms offline with a disposable signature,
runs existing runtime acceptance, and collects both exact delivery receipts.
Only after both native jobs succeed does it emit `fuul-owner-signing-0.2.0`.
A disposable signature never authenticates an update in the actual app.

On the owner machine, download/extract that single artifact, check its
source commit against the accepted GitHub run, and check out that exact
revision. From the checkout:

```bash
python tools/migration/update/owner_signing.py sign --candidate /path/to/owner-input --out "$HOME/.fuul-signing/release-v0.2.0"
```

By default the existing keys are read from `~/.fuul-signing`. OpenSSL may
prompt for the password several times. Both ZIPs are preserved byte for byte,
with new owner signatures and the original shared manifest. The program
checks fixture signatures, inventory, delivery receipts, committed publisher
fingerprint, then the final owner signatures. No partial signed output is
published. The final six assets go through the existing draft/review/promotion
gates, with previous stable version 0.0.0 for the first release. No implicit
tag, overwrite, GitHub token, private key upload or public promotion.

**Release status: HOLD until exact new CI, owner signature, installed-path
acceptance, and published assets.** Existing portable updates are limited to
schema-compatible generations; they do not prove rollback of failed writable
schema migrations. Historical Windows Python baseline remains FAIL, no waiver.
