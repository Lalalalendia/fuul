//! Signed side-by-side installation: test key never reaches public authority.
use super::super::manifest::Platform;
use super::super::bridge::portable::fixture_access::{anchor, Layout};
use super::super::trust::{
    admit, test_manifest_message, test_package_message, verify_package, VerifiedPackage,
};
use super::{fixture, key, public, ver, zip, Temp};
use ring::signature::Ed25519KeyPair;
use std::fs;

fn package(signer: &Ed25519KeyPair, platform: Platform) -> VerifiedPackage {
    let files = [(platform.executable(), b"candidate".as_slice())];
    let bytes = zip(&files);
    let mut manifest = fixture(&files, &bytes);
    let mut artifact = manifest.artifacts.windows.take().unwrap();
    artifact.filename = format!("FUUL-0.2.0-{}.zip", platform.slug());
    artifact.files[0].executable = true;
    match platform {
        Platform::WindowsX64 => manifest.artifacts.windows = Some(artifact),
        Platform::LinuxX64 => manifest.artifacts.linux = Some(artifact),
    }
    let raw = serde_json::to_vec(&manifest).unwrap();
    let signature = signer.sign(&test_manifest_message(&raw));
    let offer = admit(
        &public(signer),
        &raw,
        signature.as_ref(),
        ver("0.1.0"),
        ver("0.1.0"),
        platform,
    )
    .unwrap()
    .unwrap();
    let signature = signer.sign(&test_package_message(&offer));
    verify_package(&public(signer), offer, signature.as_ref(), bytes).unwrap()
}

#[test]
fn signed_portable_generations_preserve_original_and_reject_tampering() {
    let root = Temp::new();
    let root_path = root.0.canonicalize().unwrap();
    let platform = Platform::native().unwrap();
    let original = root_path.join(platform.executable());
    fs::write(&original, b"original").unwrap();
    let unrelated = root_path.join("user-data.bin");
    fs::write(&unrelated, b"keep").unwrap();
    let signer = key();
    let public = public(&signer);
    let package = package(&signer, platform);
    let layout = Layout::open(&root_path, platform, true).unwrap().unwrap();
    assert!(Layout::open(&root_path, platform, false).is_err());
    layout.prepare(&public, &package, ver("0.1.0")).unwrap();
    let candidate = layout.select(&public, ver("0.1.0")).unwrap().unwrap();
    let executable = candidate.app.join(platform.executable());
    assert_eq!(fs::read(&executable).unwrap(), b"candidate");
    assert_eq!(anchor(&executable).unwrap(), root_path);
    assert_eq!(fs::read(&original).unwrap(), b"original");
    assert_eq!(fs::read(&unrelated).unwrap(), b"keep");
    assert!(layout.select(&[7; 32], ver("0.1.0")).is_err());
    layout.confirm(&candidate).unwrap();
    assert!(layout.select(&public, ver("0.2.0")).unwrap().is_none());
    fs::write(&executable, b"tampered!").unwrap();
    assert!(layout.select(&public, ver("0.1.0")).is_err());
    fs::remove_dir_all(candidate.app.parent().unwrap()).unwrap();
    assert!(layout.select(&public, ver("0.1.0")).is_err());
    assert_eq!(fs::read(&original).unwrap(), b"original");
    println!("PASS signed portable stage, independent revalidation, monotonic floor, preserved originals");
}
