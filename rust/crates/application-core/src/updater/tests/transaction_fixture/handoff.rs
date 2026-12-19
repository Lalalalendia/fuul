//! Real old process shutdown followed by independent control-process handoff.
use super::super::super::transaction::{FixtureInstall, Recovery};
use super::{current, data_unchanged, package, platform, probe, seed, ver, wait_boundary, Temp};
use std::fs;
use std::io::Write;
use std::path::Path;
use std::process::{Child, Command, ExitStatus, Stdio};
use std::time::{Duration, Instant};

const HANDOFF: &str = "updater::tests::transaction_fixture::handoff::handoff_child";

struct OwnedChild(Child);

impl OwnedChild {
    fn wait(&mut self) -> ExitStatus {
        let start = Instant::now();
        loop {
            if let Some(status) = self.0.try_wait().unwrap() {
                return status;
            }
            assert!(
                start.elapsed() < Duration::from_secs(30),
                "fixture child exit timeout"
            );
            std::thread::sleep(Duration::from_millis(20));
        }
    }
}

impl Drop for OwnedChild {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

fn acquire_after_handoff(root: &Path) -> FixtureInstall {
    let start = Instant::now();
    loop {
        if let Ok(install) = FixtureInstall::open(root) {
            return install;
        }
        assert!(
            start.elapsed() < Duration::from_secs(20),
            "control handoff lock timeout"
        );
        std::thread::sleep(Duration::from_millis(20));
    }
}

#[test]
#[ignore = "spawned only by the independent handoff parent"]
fn handoff_child() {
    let root = std::env::var_os("FUUL_UPDATE_FIXTURE_ROOT").unwrap();
    let root = Path::new(&root);
    let expected = std::env::var("FUUL_UPDATE_HANDOFF_EXPECTED").unwrap();
    assert!(
        FixtureInstall::open(root).is_err(),
        "front door must own lock"
    );
    fs::write(root.join("boundary"), "handoff-waiting").unwrap();
    let install = acquire_after_handoff(root);
    install.retain().unwrap();
    install.activate().unwrap();
    let outcome = install.finish_fixture(probe).unwrap();
    assert_eq!(format!("{outcome:?}"), expected);
}

fn start_old(root: &Path, install: &FixtureInstall) -> OwnedChild {
    let mut child = OwnedChild(
        Command::new(install.current().join(platform().executable()))
            .arg("--fixture-session")
            .arg(root.join("boundary"))
            .current_dir(install.current())
            .stdin(Stdio::piped())
            .stdout(Stdio::null())
            .spawn()
            .unwrap(),
    );
    wait_boundary(root, &mut child.0, "0.1.0");
    child
}

fn start_control(root: &Path, outcome: Recovery) -> OwnedChild {
    let mut child = OwnedChild(
        Command::new(std::env::current_exe().unwrap())
            .args(["--exact", HANDOFF, "--ignored", "--nocapture"])
            .env("FUUL_UPDATE_FIXTURE_ROOT", root)
            .env("FUUL_UPDATE_HANDOFF_EXPECTED", format!("{outcome:?}"))
            .stdin(Stdio::null())
            .spawn()
            .unwrap(),
    );
    wait_boundary(root, &mut child.0, "handoff-waiting");
    child
}

#[test]
#[ignore = "M10 CI builds independent native fixture executables"]
fn real_process_shutdown_and_control_handoff() {
    let old = fs::read(std::env::var_os("FUUL_UPDATE_V1").unwrap()).unwrap();
    let good = fs::read(std::env::var_os("FUUL_UPDATE_V2").unwrap()).unwrap();
    let bad = fs::read(std::env::var_os("FUUL_UPDATE_BAD").unwrap()).unwrap();
    for (candidate, outcome) in [(good, Recovery::Confirmed), (bad, Recovery::RolledBack)] {
        let root = Temp::new();
        seed(&root.0, &old);
        let install = FixtureInstall::open(&root.0).unwrap();
        let mut old_process = start_old(&root.0, &install);
        install.prepare(ver("0.1.0"), &package(&candidate)).unwrap();
        let mut control = start_control(&root.0, outcome);
        assert!(old_process.0.try_wait().unwrap().is_none());
        assert_eq!(current(&root.0), old);
        assert!(!root.0.join(".fuul-update/previous").exists());
        old_process
            .0
            .stdin
            .take()
            .unwrap()
            .write_all(b"shutdown\n")
            .unwrap();
        assert!(old_process.wait().success());
        // The helper must still be waiting while the parent owns the lock.
        assert!(control.0.try_wait().unwrap().is_none());
        drop(install);
        assert!(control.wait().success());
        let installed = FixtureInstall::open(&root.0).unwrap();
        assert_eq!(installed.recover().unwrap(), Recovery::NothingToDo);
        let (version, bytes) = if outcome == Recovery::Confirmed {
            ("0.2.0", &candidate)
        } else {
            ("0.1.0", &old)
        };
        probe(&installed.current(), version).unwrap();
        assert_eq!(&current(&root.0), bytes);
        data_unchanged(&root.0);
        println!("PASS real process shutdown and independent control handoff: {outcome:?}");
    }
}
