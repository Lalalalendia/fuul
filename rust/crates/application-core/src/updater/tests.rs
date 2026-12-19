//! Real ephemeral Ed25519 signing and ZIP checks. No publisher secret in Git.
use super::archive::stage;
use super::manifest::{Artifact, Artifacts, FileSpec, Manifest, Platform, Version};
use super::trust::{
    admit, digest, test_manifest_message, test_package_message, verify_package, VerifiedOffer,
};
use ring::rand::{SecureRandom, SystemRandom};
use ring::signature::{Ed25519KeyPair, KeyPair};
use std::fs;
use std::io::{Cursor, Write};
use std::path::PathBuf;
use zip::write::SimpleFileOptions;

fn key() -> Ed25519KeyPair {
    let document = Ed25519KeyPair::generate_pkcs8(&SystemRandom::new()).unwrap();
    Ed25519KeyPair::from_pkcs8(document.as_ref()).unwrap()
}

fn public(key: &Ed25519KeyPair) -> [u8; 32] {
    key.public_key().as_ref().try_into().unwrap()
}

fn ver(raw: &str) -> Version {
    Version::parse(raw).unwrap()
}

fn offer(key: &Ed25519KeyPair, raw: &[u8]) -> Option<VerifiedOffer> {
    let sig = key.sign(&test_manifest_message(raw));
    admit(
        &public(key),
        raw,
        sig.as_ref(),
        ver("0.1.0"),
        ver("0.1.0"),
        Platform::WindowsX64,
    )
    .unwrap()
}

fn zip(files: &[(&str, &[u8])]) -> Vec<u8> {
    let mut writer = zip::ZipWriter::new(Cursor::new(Vec::new()));
    for (name, bytes) in files {
        writer
            .start_file(*name, SimpleFileOptions::default())
            .unwrap();
        writer.write_all(bytes).unwrap();
    }
    writer.finish().unwrap().into_inner()
}

fn fixture(files: &[(&str, &[u8])], archive: &[u8]) -> Manifest {
    let entries = files
        .iter()
        .map(|(path, bytes)| FileSpec {
            path: (*path).to_owned(),
            size: bytes.len() as u64,
            sha256: digest(bytes),
            executable: *path == "fuul.exe",
        })
        .collect();
    Manifest {
        schema: 1,
        product: "FUUL".into(),
        channel: "stable".into(),
        version: "0.2.0".into(),
        source_commit: "a".repeat(40),
        cargo_lock_sha256: "b".repeat(64),
        artifacts: Artifacts {
            windows: Some(Artifact {
                filename: "FUUL-0.2.0-windows-x64.zip".into(),
                size: archive.len() as u64,
                sha256: digest(archive),
                files: entries,
            }),
            linux: None,
        },
    }
}

struct Temp(PathBuf);
impl Temp {
    fn new() -> Self {
        let mut id = [0u8; 16];
        SystemRandom::new().fill(&mut id).unwrap();
        let name: String = id.iter().map(|byte| format!("{byte:02x}")).collect();
        let path = std::env::temp_dir().join(format!("fuul-updater-test-{name}"));
        fs::create_dir(&path).unwrap();
        Self(path)
    }
}
impl Drop for Temp {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

#[test]
fn signed_offer_package_and_new_stage_preserve_existing_data() {
    let key = key();
    let files: &[(&str, &[u8])] = &[
        ("fuul.exe", b"fixture-v2"),
        ("runtime/driver.bin", b"runtime"),
    ];
    let archive = zip(files);
    let raw = serde_json::to_vec(&fixture(files, &archive)).unwrap();
    let offer = offer(&key, &raw).unwrap();
    assert_eq!(offer.version(), ver("0.2.0"));
    assert_eq!(
        offer.url(),
        "https://github.com/Lalalalendia/fuul/releases/download/v0.2.0/FUUL-0.2.0-windows-x64.zip"
    );
    let signature = key.sign(&test_package_message(&offer));
    let package = verify_package(&public(&key), offer, signature.as_ref(), archive).unwrap();
    let root = Temp::new();
    let data = root.0.join("user.sqlite");
    fs::write(&data, b"preserve user data").unwrap();
    let current = root.0.join("current");
    fs::create_dir(&current).unwrap();
    fs::write(current.join("fuul.exe"), b"fixture-v1").unwrap();
    let result = stage(&package, &root.0).unwrap();
    assert_eq!(result.version(), ver("0.2.0"));
    for (name, bytes) in files {
        assert_eq!(fs::read(result.directory().join(name)).unwrap(), *bytes);
    }
    assert!(stage(&package, &root.0).is_err());
    assert_eq!(fs::read(current.join("fuul.exe")).unwrap(), b"fixture-v1");
    assert_eq!(fs::read(&data).unwrap(), b"preserve user data");
    println!("PASS signed FUUL offer, independent package signature, staged file hashes and old-data preservation");
}

fn reject_manifest(key: &Ed25519KeyPair, raw: &[u8], current: Version, floor: Version) {
    let signature = key.sign(&test_manifest_message(raw));
    assert!(admit(
        &public(key),
        raw,
        signature.as_ref(),
        current,
        floor,
        Platform::WindowsX64
    )
    .is_err());
}

#[test]
fn signed_schema_version_and_identity_are_strict() {
    let key = key();
    let files: &[(&str, &[u8])] = &[("fuul.exe", b"fixture")];
    let archive = zip(files);
    let manifest = fixture(files, &archive);
    let value = serde_json::to_value(manifest).unwrap();
    for (field, bad) in [
        ("schema", serde_json::json!(2)),
        ("product", serde_json::json!("Akula")),
        ("channel", serde_json::json!("beta")),
        ("version", serde_json::json!("00.2.0")),
        ("source_commit", serde_json::json!("invalid")),
        ("cargo_lock_sha256", serde_json::json!("invalid")),
        ("publisher_key", serde_json::json!("untrusted")),
    ] {
        let mut changed = value.clone();
        changed[field] = bad;
        reject_manifest(
            &key,
            &serde_json::to_vec(&changed).unwrap(),
            ver("0.1.0"),
            ver("0.1.0"),
        );
    }
    let raw = serde_json::to_vec(&value).unwrap();
    reject_manifest(&key, &raw, ver("0.3.0"), ver("0.1.0"));
    reject_manifest(&key, &raw, ver("0.1.0"), ver("0.3.0"));
    let signature = key.sign(&test_manifest_message(&raw));
    assert!(admit(
        &public(&key),
        &raw,
        signature.as_ref(),
        ver("0.2.0"),
        ver("0.1.0"),
        Platform::WindowsX64
    )
    .unwrap()
    .is_none());
    assert!(admit(
        &public(&key),
        &raw,
        signature.as_ref(),
        ver("0.1.0"),
        ver("0.1.0"),
        Platform::LinuxX64
    )
    .is_err());
    let duplicate = format!(
        "{{\"product\":\"FUUL\",{}",
        std::str::from_utf8(&raw).unwrap().trim_start_matches('{')
    );
    reject_manifest(&key, duplicate.as_bytes(), ver("0.1.0"), ver("0.1.0"));
}

#[test]
fn tampered_signatures_and_same_size_payload_fail() {
    let signer = key();
    let attacker = key();
    let files: &[(&str, &[u8])] = &[("fuul.exe", b"fixture")];
    let archive = zip(files);
    let raw = serde_json::to_vec(&fixture(files, &archive)).unwrap();
    let signature = signer.sign(&test_manifest_message(&raw));
    assert!(admit(
        &public(&attacker),
        &raw,
        signature.as_ref(),
        ver("0.1.0"),
        ver("0.1.0"),
        Platform::WindowsX64
    )
    .is_err());
    let mut altered = raw.clone();
    altered.push(b' ');
    assert!(admit(
        &public(&signer),
        &altered,
        signature.as_ref(),
        ver("0.1.0"),
        ver("0.1.0"),
        Platform::WindowsX64
    )
    .is_err());
    for corrupt in ["same-size", "short", "wrong-key"] {
        let offer = offer(&signer, &raw).unwrap();
        let mut bytes = archive.clone();
        let signature = if corrupt == "wrong-key" {
            attacker.sign(&test_package_message(&offer))
        } else {
            signer.sign(&test_package_message(&offer))
        };
        if corrupt == "same-size" {
            bytes[0] ^= 1;
        } else if corrupt == "short" {
            bytes.pop();
        }
        assert!(verify_package(&public(&signer), offer, signature.as_ref(), bytes).is_err());
    }
}

#[test]
fn unsafe_signed_paths_and_unsigned_zip_entries_fail_closed() {
    let signer = key();
    let base: &[(&str, &[u8])] = &[("fuul.exe", b"fixture")];
    let archive = zip(base);
    for path in [
        "../escape",
        "/absolute",
        "C:/escape",
        "aux.txt",
        "a/../b",
        "FUUL.EXE",
        "fuul.exe/child",
        "a\\b",
    ] {
        let mut manifest = fixture(base, &archive);
        manifest
            .artifacts
            .windows
            .as_mut()
            .unwrap()
            .files
            .push(FileSpec {
                path: path.into(),
                size: 1,
                sha256: digest(b"x"),
                executable: false,
            });
        reject_manifest(
            &signer,
            &serde_json::to_vec(&manifest).unwrap(),
            ver("0.1.0"),
            ver("0.1.0"),
        );
    }
    let root = Temp::new();
    for entries in [
        vec![
            ("fuul.exe", b"fixture".as_slice()),
            ("extra", b"x".as_slice()),
        ],
        vec![("fuul.exe", b"altered".as_slice())],
        vec![("../escape", b"fixture".as_slice())],
    ] {
        let archive = zip(&entries);
        let raw = serde_json::to_vec(&fixture(base, &archive)).unwrap();
        let offer = offer(&signer, &raw).unwrap();
        let sig = signer.sign(&test_package_message(&offer));
        let package = verify_package(&public(&signer), offer, sig.as_ref(), archive).unwrap();
        let parent = Temp::new();
        assert!(stage(&package, &parent.0).is_err());
        assert!(!parent.0.join("escape").exists());
    }
    assert_eq!(fs::read_dir(&root.0).unwrap().count(), 0);
}

#[test]
fn strict_versions_compare_numerically() {
    for version in [
        "v1.0.0",
        "1.0",
        "1.0.0-beta",
        "01.0.0",
        "1.0.0.0",
        "1.0.4294967296",
        " 1.0.0",
    ] {
        assert!(Version::parse(version).is_err(), "{version}");
    }
    assert!(ver("1.10.0") > ver("1.9.9"));
    assert_eq!(
        super::channel_ready(),
        cfg!(feature = "stable-updater") && Platform::native().is_some()
    );
}

mod transaction_fixture;

mod controller_fixture;

mod portable_fixture;
