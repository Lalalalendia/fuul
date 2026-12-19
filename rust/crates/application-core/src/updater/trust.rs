//! A sealed offer and package exist only after publisher authentication.
//! Ed25519 verification uses ring; no cryptographic primitives are reimplemented.
use super::manifest::{hex, Artifact, Manifest, Platform, Version, MAX_MANIFEST};
use ring::signature::{UnparsedPublicKey, ED25519};
use sha2::{Digest, Sha256};

type Result<T> = std::result::Result<T, String>;

// Owner-provided Ed25519 public key; the domain-separated proof of
// possession was independently verified on 2026-12-19. No private key in Git.
pub(super) const PUBLISHER_KEY: Option<[u8; 32]> = Some([
    0x8e, 0xaa, 0x38, 0xe3, 0x7b, 0x62, 0x76, 0xd9, 0x33, 0x57, 0xfc, 0x48, 0x8c, 0x3c, 0xa8, 0x3e,
    0x41, 0x5f, 0x59, 0x68, 0x97, 0x0f, 0x6e, 0xa8, 0x5a, 0x22, 0xbe, 0xb1, 0x41, 0xe9, 0x01, 0xac,
]);

// Owner approved activation for explicitly packaged stable builds.
// Default developer and fixture builds remain offline. No runtime override.
const STABLE_CHANNEL_ENABLED: bool = cfg!(feature = "stable-updater");

const fn channel_allowed(key_present: bool, native: bool, enabled: bool) -> bool {
    key_present && native && enabled
}

pub(super) const fn channel_ready() -> bool {
    channel_allowed(
        PUBLISHER_KEY.is_some(),
        Platform::native().is_some(),
        STABLE_CHANNEL_ENABLED,
    )
}

const MANIFEST_DOMAIN: &[u8] = b"FUUL-MANIFEST-V1\0";
const PACKAGE_DOMAIN: &[u8] = b"FUUL-PACKAGE-V1\0";

pub(super) fn digest(bytes: &[u8]) -> String {
    format!("{:x}", Sha256::digest(bytes))
}

fn message(domain: &[u8], data: &[u8]) -> Vec<u8> {
    let mut out = domain.to_vec();
    out.extend_from_slice(data);
    out
}

fn verify(key: &[u8; 32], message: &[u8], signature: &[u8]) -> Result<()> {
    if signature.len() != 64 {
        return Err("invalid Ed25519 signature length".into());
    }
    UnparsedPublicKey::new(&ED25519, key)
        .verify(message, signature)
        .map_err(|_| "FUUL publisher signature invalid".into())
}

pub struct VerifiedOffer {
    version: Version,
    platform: Platform,
    artifact: Artifact,
    raw_manifest: Vec<u8>,
    manifest_signature: Vec<u8>,
}

impl VerifiedOffer {
    pub fn version(&self) -> Version {
        self.version
    }

    pub fn platform(&self) -> Platform {
        self.platform
    }

    pub fn filename(&self) -> &str {
        &self.artifact.filename
    }

    pub fn size(&self) -> u64 {
        self.artifact.size
    }

    pub fn sha256(&self) -> &str {
        &self.artifact.sha256
    }

    pub(super) fn artifact(&self) -> &Artifact {
        &self.artifact
    }

    pub(super) fn manifest_proof(&self) -> (&[u8], &[u8]) {
        (&self.raw_manifest, &self.manifest_signature)
    }

    pub(super) fn url(&self) -> String {
        format!(
            "https://github.com/Lalalalendia/fuul/releases/download/v{}/{}",
            self.version, self.artifact.filename
        )
    }
}

pub struct VerifiedPackage {
    offer: VerifiedOffer,
    bytes: Vec<u8>,
}

impl VerifiedPackage {
    pub fn offer(&self) -> &VerifiedOffer {
        &self.offer
    }

    pub(super) fn bytes(&self) -> &[u8] {
        &self.bytes
    }
}

pub(super) fn admit(
    key: &[u8; 32],
    raw: &[u8],
    signature: &[u8],
    current: Version,
    floor: Version,
    platform: Platform,
) -> Result<Option<VerifiedOffer>> {
    if raw.is_empty() || raw.len() as u64 > MAX_MANIFEST {
        return Err("signed manifest outside size limit".into());
    }
    verify(key, &message(MANIFEST_DOMAIN, raw), signature)?;
    let manifest: Manifest = serde_json::from_slice(raw).map_err(|err| err.to_string())?;
    Ok(manifest
        .select(current, floor, platform)?
        .map(|(version, artifact)| VerifiedOffer {
            version,
            platform,
            artifact,
            raw_manifest: raw.to_vec(),
            manifest_signature: signature.to_vec(),
        }))
}

/// Sign a domain-separated digest of the exact archive bytes independently
/// from its manifest. This is FUUL's protocol, not the Minisign wire format.
fn package_message(offer: &VerifiedOffer) -> Vec<u8> {
    let canonical = format!(
        "{}\n{}\n{}\n{}\n",
        offer.version, offer.artifact.filename, offer.artifact.size, offer.artifact.sha256
    );
    message(PACKAGE_DOMAIN, canonical.as_bytes())
}

pub(super) fn verify_package(
    key: &[u8; 32],
    offer: VerifiedOffer,
    signature: &[u8],
    bytes: Vec<u8>,
) -> Result<VerifiedPackage> {
    if bytes.len() as u64 != offer.size()
        || !hex(offer.sha256(), 64)
        || digest(&bytes) != offer.sha256()
    {
        return Err("archive differs from signed byte count or SHA-256".into());
    }
    verify(key, &package_message(&offer), signature)?;
    Ok(VerifiedPackage { offer, bytes })
}

#[cfg(test)]
pub(super) fn test_manifest_message(raw: &[u8]) -> Vec<u8> {
    message(MANIFEST_DOMAIN, raw)
}

#[cfg(test)]
pub(super) fn test_package_message(offer: &VerifiedOffer) -> Vec<u8> {
    package_message(offer)
}

#[cfg(test)]
mod channel_tests {
    use super::{channel_allowed, channel_ready, PUBLISHER_KEY};
    use crate::updater::manifest::Platform;

    #[test]
    fn publisher_pin_alone_cannot_activate_stable_channel() {
        for key in [false, true] {
            for native in [false, true] {
                for enabled in [false, true] {
                    assert_eq!(
                        channel_allowed(key, native, enabled),
                        key && native && enabled
                    );
                }
            }
        }
        assert!(PUBLISHER_KEY.is_some());
        assert_eq!(
            channel_ready(),
            cfg!(feature = "stable-updater") && Platform::native().is_some()
        );
        if channel_ready() {
            println!("PASS explicitly enabled stable build uses the pinned publisher");
        } else {
            println!("PASS stable channel independently closed even with a publisher pin");
        }
    }
}
