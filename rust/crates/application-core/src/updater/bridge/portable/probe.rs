//! Real read-only candidate GUI startup before selecting new executables.
//! No schema migration, user library copy, or automated data rollback.
use super::super::super::manifest::Platform;
use super::super::super::tree::{io, ordinary, Result};
use fuul_storage_core::workspace_profile;
use std::{
    path::Path,
    process::{Command, Stdio},
    thread,
    time::{Duration, Instant},
};

fn pending(root: &Path) -> Result<()> {
    for name in [
        ".legacy_import_pending.json",
        ".fuul_restore_txn",
        ".fuul-managed-update-pending",
        ".fuul-checkpoint-projection",
        ".fuul_glossary_txn.json",
        "db_backups/restore_pending.json",
    ] {
        if ordinary(&root.join(name))?.is_some() {
            return Err("pending profile recovery prevents update".into());
        }
    }
    if let Some(parent) = root.parent() {
        if ordinary(&parent.join(".legacy_import_pending.json"))?.is_some() {
            return Err("pending legacy import prevents update".into());
        }
    }
    Ok(())
}

pub(super) fn check(app: &Path, profile: &Path, platform: Platform) -> Result<()> {
    let profile = profile.canonicalize().map_err(io)?;
    if !workspace_profile::is_live(&profile).map_err(|error| error.to_string())? {
        return Err("portable upgrade requires an admitted existing profile".into());
    }
    let _owner = workspace_profile::owner_lock(&profile).map_err(|error| error.to_string())?;
    let _writer =
        workspace_profile::live_writer_lock(&profile).map_err(|error| error.to_string())?;
    pending(&profile)?;
    let mut child = Command::new(app.join(platform.executable()))
        .arg("--portable-health-check")
        .arg(profile.join("projects.sqlite3"))
        .current_dir(app)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .map_err(io)?;
    let start = Instant::now();
    loop {
        if let Some(status) = child.try_wait().map_err(io)? {
            return if status.success() {
                Ok(())
            } else {
                Err("new FUUL failed its read-only profile startup check".into())
            };
        }
        if start.elapsed() >= Duration::from_secs(90) {
            let _ = child.kill();
            let _ = child.wait();
            return Err("new FUUL read-only startup timed out; old files retained".into());
        }
        thread::sleep(Duration::from_millis(100));
    }
}
