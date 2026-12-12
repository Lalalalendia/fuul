//! Signed fixture transaction, actual independent process interruption and
//! two distinct native executable versions. Test-only ephemeral signing.
use super::super::manifest::Platform;
use super::super::transaction::{FixtureInstall, Recovery};
use super::super::trust::{
    admit, test_manifest_message, test_package_message, verify_package, VerifiedPackage,
};
use super::{fixture, key, public, ver, zip, Temp};
use std::fs;
use std::path::Path;
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

fn platform() -> Platform {
    Platform::native().unwrap()
}

fn package(bytes: &[u8]) -> VerifiedPackage {
    let platform = platform();
    let files = [
        (platform.executable(), bytes),
        ("runtime/driver.bin", b"v2 runtime".as_slice()),
    ];
    let archive = zip(&files);
    let mut manifest = fixture(&files, &archive);
    let mut artifact = manifest.artifacts.windows.take().unwrap();
    artifact.filename = format!("FUUL-0.2.0-{}.zip", platform.slug());
    artifact.files[0].executable = true;
    match platform {
        Platform::WindowsX64 => manifest.artifacts.windows = Some(artifact),
        Platform::LinuxX64 => manifest.artifacts.linux = Some(artifact),
    }
    let raw = serde_json::to_vec(&manifest).unwrap();
    let key = key();
    let sig = key.sign(&test_manifest_message(&raw));
    let offer = admit(
        &public(&key),
        &raw,
        sig.as_ref(),
        ver("0.1.0"),
        ver("0.1.0"),
        platform,
    )
    .unwrap()
    .unwrap();
    let sig = key.sign(&test_package_message(&offer));
    verify_package(&public(&key), offer, sig.as_ref(), archive).unwrap()
}

fn seed(root: &Path, old: &[u8]) {
    fs::write(
        root.join(".fuul-install-fixture"),
        b"FUUL disposable installation v1\n",
    )
    .unwrap();
    fs::create_dir(root.join("current")).unwrap();
    let exe = root.join("current").join(platform().executable());
    fs::write(&exe, old).unwrap();
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        fs::set_permissions(exe, fs::Permissions::from_mode(0o755)).unwrap();
    }
    fs::write(root.join("user.sqlite"), b"unchanged profile data").unwrap();
    fs::write(root.join("current/settings-runtime.txt"), b"v1 runtime").unwrap();
}

fn current(root: &Path) -> Vec<u8> {
    fs::read(root.join("current").join(platform().executable())).unwrap()
}

fn data_unchanged(root: &Path) {
    assert_eq!(
        fs::read(root.join("user.sqlite")).unwrap(),
        b"unchanged profile data"
    );
}

fn activate(install: &FixtureInstall, new: &[u8]) {
    install.prepare(ver("0.1.0"), &package(new)).unwrap();
    install.retain().unwrap();
    install.activate().unwrap();
}

#[test]
fn signed_transaction_confirm_retains_predecessor_and_refuses_duplicate() {
    let root = Temp::new();
    assert!(FixtureInstall::open(&root.0).is_err());
    seed(&root.0, b"old generation");
    let install = FixtureInstall::open(&root.0).unwrap();
    assert!(FixtureInstall::open(&root.0).is_err());
    activate(&install, b"new generation");
    assert_eq!(
        install
            .finish_fixture(|_, version| {
                assert_eq!(version, "0.2.0");
                Ok(())
            })
            .unwrap(),
        Recovery::Confirmed
    );
    assert_eq!(current(&root.0), b"new generation");
    assert_eq!(
        fs::read(
            root.0
                .join(".fuul-history-0.2.0/previous")
                .join(platform().executable())
        )
        .unwrap(),
        b"old generation"
    );
    assert!(install
        .prepare(ver("0.2.0"), &package(b"same version"))
        .is_err());
    assert_eq!(install.recover().unwrap(), Recovery::NothingToDo);
    data_unchanged(&root.0);
}

#[test]
fn tampered_stage_and_failed_health_never_replace_predecessor() {
    let root = Temp::new();
    seed(&root.0, b"old generation");
    let install = FixtureInstall::open(&root.0).unwrap();
    install
        .prepare(ver("0.1.0"), &package(b"new generation"))
        .unwrap();
    fs::write(
        root.0
            .join(".fuul-update/fuul-stage-0.2.0")
            .join(platform().executable()),
        b"bad generation",
    )
    .unwrap();
    assert!(install.retain().is_err());
    assert_eq!(install.recover().unwrap(), Recovery::RolledBack);
    assert_eq!(current(&root.0), b"old generation");

    let root = Temp::new();
    seed(&root.0, b"old generation");
    let install = FixtureInstall::open(&root.0).unwrap();
    activate(&install, b"new generation");
    assert_eq!(
        install
            .finish_fixture(|_, _| Err("failed startup".into()))
            .unwrap(),
        Recovery::RolledBack
    );
    assert_eq!(current(&root.0), b"old generation");
    assert_eq!(
        fs::read(
            root.0
                .join(".fuul-history-0.2.0/failed")
                .join(platform().executable())
        )
        .unwrap(),
        b"new generation"
    );
    data_unchanged(&root.0);
}

const CHILD: &str = "updater::tests::transaction_fixture::interrupted_update_child";

#[test]
#[ignore = "spawned only by the independent process interruption test"]
fn interrupted_update_child() {
    let root = std::env::var_os("FUUL_UPDATE_FIXTURE_ROOT").unwrap();
    let root = Path::new(&root);
    let phase = std::env::var("FUUL_UPDATE_FIXTURE_PHASE").unwrap();
    let install = FixtureInstall::open(root).unwrap();
    install
        .prepare(ver("0.1.0"), &package(b"new generation"))
        .unwrap();
    if phase != "prepared" {
        install.retain().unwrap();
    }
    if matches!(phase.as_str(), "activated" | "rollback-gap") {
        install.activate().unwrap();
    }
    if phase == "rollback-gap" {
        fs::rename(install.current(), root.join(".fuul-update/failed")).unwrap();
    }
    fs::write(root.join("boundary"), phase).unwrap();
    loop {
        std::thread::sleep(Duration::from_millis(100));
    }
}

fn wait_boundary(root: &Path, child: &mut std::process::Child, phase: &str) {
    let start = Instant::now();
    loop {
        if fs::read_to_string(root.join("boundary")).ok().as_deref() == Some(phase) {
            return;
        }
        if child.try_wait().unwrap().is_some() || start.elapsed() > Duration::from_secs(30) {
            let _ = child.kill();
            let _ = child.wait();
            panic!("child did not reach transaction boundary: {phase}");
        }
        std::thread::sleep(Duration::from_millis(20));
    }
}

#[test]
fn cold_recovery_after_independent_process_termination() {
    for phase in ["prepared", "retained", "activated", "rollback-gap"] {
        let root = Temp::new();
        seed(&root.0, b"old generation");
        let mut child = Command::new(std::env::current_exe().unwrap())
            .args(["--exact", CHILD, "--ignored", "--nocapture"])
            .env("FUUL_UPDATE_FIXTURE_ROOT", &root.0)
            .env("FUUL_UPDATE_FIXTURE_PHASE", phase)
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .spawn()
            .unwrap();
        wait_boundary(&root.0, &mut child, phase);
        let busy = FixtureInstall::open(&root.0).is_err();
        child.kill().unwrap();
        child.wait().unwrap();
        assert!(busy);
        let recovery = FixtureInstall::open(&root.0).unwrap();
        assert_eq!(recovery.recover().unwrap(), Recovery::RolledBack);
        assert_eq!(current(&root.0), b"old generation");
        assert_eq!(recovery.recover().unwrap(), Recovery::NothingToDo);
        data_unchanged(&root.0);
        println!("PASS independent process termination and cold recovery: {phase}");
    }
}

fn probe(directory: &Path, expected: &str) -> Result<(), String> {
    let mut child = Command::new(directory.join(platform().executable()))
        .arg("--fixture-health")
        .current_dir(directory)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .map_err(|error| error.to_string())?;
    let start = Instant::now();
    loop {
        if child
            .try_wait()
            .map_err(|error| error.to_string())?
            .is_some()
        {
            let output = child
                .wait_with_output()
                .map_err(|error| error.to_string())?;
            let wanted = format!("FUUL fixture {expected}");
            if output.status.success() && String::from_utf8_lossy(&output.stdout).trim() == wanted {
                return Ok(());
            }
            return Err("fixture health receipt mismatch".into());
        }
        if start.elapsed() > Duration::from_secs(10) {
            let _ = child.kill();
            let _ = child.wait();
            return Err("fixture health timed out".into());
        }
        std::thread::sleep(Duration::from_millis(20));
    }
}

#[test]
#[ignore = "M10 CI builds three independent native fixture executables"]
fn real_executable_upgrade_and_rollback() {
    let old = fs::read(std::env::var_os("FUUL_UPDATE_V1").unwrap()).unwrap();
    let good = fs::read(std::env::var_os("FUUL_UPDATE_V2").unwrap()).unwrap();
    let bad = fs::read(std::env::var_os("FUUL_UPDATE_BAD").unwrap()).unwrap();
    assert_ne!(old, good);
    assert_ne!(good, bad);
    for (candidate, outcome) in [(good, Recovery::Confirmed), (bad, Recovery::RolledBack)] {
        let root = Temp::new();
        seed(&root.0, &old);
        let install = FixtureInstall::open(&root.0).unwrap();
        probe(&install.current(), "0.1.0").unwrap();
        activate(&install, &candidate);
        assert_eq!(install.finish_fixture(probe).unwrap(), outcome);
        let (expected, bytes) = if outcome == Recovery::Confirmed {
            ("0.2.0", &candidate)
        } else {
            ("0.1.0", &old)
        };
        probe(&install.current(), expected).unwrap();
        assert_eq!(&current(&root.0), bytes);
        data_unchanged(&root.0);
        println!("PASS real distinct executable upgrade: {outcome:?}");
    }
}

// The handoff test process is the trusted test binary outside current/.
// No public production API accepts an arbitrary handoff command.
mod handoff;

mod signed_release;
