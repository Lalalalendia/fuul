//! Consume an independently packaged and OpenSSL-signed release in the
//! real Rust transaction. The external test public key is not production trust.
use super::super::super::release_lab::read_offline_package;
use super::super::super::transaction::{FixtureInstall, Recovery};
use super::{current, data_unchanged, probe, seed, ver, Temp};
use std::fs;
use std::path::PathBuf;

#[test]
#[ignore = "CI supplies independently signed native release"]
fn openssl_release_upgrade() {
    let release = PathBuf::from(std::env::var_os("FUUL_UPDATE_RELEASE").unwrap());
    let public = PathBuf::from(std::env::var_os("FUUL_UPDATE_PUBLIC_KEY").unwrap());
    let old = fs::read(std::env::var_os("FUUL_UPDATE_V1").unwrap()).unwrap();
    let new = fs::read(std::env::var_os("FUUL_UPDATE_V2").unwrap()).unwrap();
    let package = read_offline_package(&release, &public, ver("0.1.0"), ver("0.1.0")).unwrap();
    let root = Temp::new();
    seed(&root.0, &old);
    let install = FixtureInstall::open(&root.0).unwrap();
    probe(&install.current(), "0.1.0").unwrap();
    install.prepare(ver("0.1.0"), &package).unwrap();
    install.retain().unwrap();
    install.activate().unwrap();
    assert_eq!(install.finish_fixture(probe).unwrap(), Recovery::Confirmed);
    assert_eq!(current(&root.0), new);
    data_unchanged(&root.0);
    println!("PASS external OpenSSL signed release consumed by actual FUUL transaction");
}
