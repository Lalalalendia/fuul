//! Offline release verification, deliberately separate from production trust.
//! An operator-supplied key can verify and preview an isolated release, but
//! cannot construct a publicly transferable production update package.
use super::super::archive::stage;
use super::super::manifest::{Platform, Version, MAX_MANIFEST};
use super::super::tree::{io, is_dir, ordinary, Result};
use super::super::trust::{admit, verify_package, VerifiedPackage};
use serde_json::{json, Value};
use std::fs::File;
use std::io::Read;
use std::path::Path;

fn bounded(path: &Path, maximum: u64) -> Result<Vec<u8>> {
    if !ordinary(path)?.is_some_and(|meta| meta.is_file() && meta.len() <= maximum) {
        return Err("missing or oversized release file".into());
    }
    let mut bytes = Vec::new();
    File::open(path)
        .map_err(io)?
        .take(maximum + 1)
        .read_to_end(&mut bytes)
        .map_err(io)?;
    if bytes.is_empty() || bytes.len() as u64 > maximum {
        return Err("release file outside size budget".into());
    }
    Ok(bytes)
}

pub(in crate::updater) fn read_offline_package(
    release: &Path,
    public_key: &Path,
    current: Version,
    floor: Version,
) -> Result<VerifiedPackage> {
    if !is_dir(release)? {
        return Err("missing release directory".into());
    }
    let key: [u8; 32] = bounded(public_key, 32)?
        .try_into()
        .map_err(|_| "expected raw 32-byte Ed25519 public key")?;
    let platform = Platform::native().ok_or("unsupported verifier platform")?;
    let raw = bounded(&release.join("latest.json"), MAX_MANIFEST)?;
    let signature = bounded(&release.join("latest.json.sig"), 64)?;
    let offer = admit(&key, &raw, &signature, current, floor, platform)?
        .ok_or("offline candidate is not newer")?;
    let signature = bounded(&release.join(format!("{}.sig", offer.filename())), 64)?;
    let bytes = bounded(&release.join(offer.filename()), offer.size())?;
    verify_package(&key, offer, &signature, bytes)
}

/// Offline verification for operator-owned disposable staging only. The key
/// is selected out of band by the operator. This never changes the compiled
/// FUUL publisher root or returns the verified package to an installer.
pub fn verify_offline_release(
    release: &Path,
    public_key: &Path,
    current: Version,
    floor: Version,
    stage_parent: &Path,
) -> Result<Value> {
    let package = read_offline_package(release, public_key, current, floor)?;
    let offer = package.offer();
    let result = stage(&package, stage_parent)?;
    Ok(json!({
        "version": result.version().to_string(),
        "archive": offer.filename(),
        "sha256": offer.sha256(),
        "files": offer.artifact().files.len(),
        "verified_stage": result.directory(),
        "production_authority": false
    }))
}
