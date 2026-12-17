//! Verified backup and pending transaction settlement under the existing lease.
#[path = "startup/monitor_backup.rs"]
mod monitor_backup;
use crate::{
    archive, monitor_journal,
    project_store::{glossary_ops, source_monitor},
    Result,
};
use std::{
    fs::{self, File},
    path::Path,
    time::{SystemTime, UNIX_EPOCH},
};

fn absent(path: &Path) -> Result<()> {
    match fs::symlink_metadata(path) {
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(()),
        Err(error) => Err(error.into()),
        Ok(_) => Err("pending restore or recovery journal; write startup blocked".into()),
    }
}

fn backup_directory(root: &Path) -> Result<std::path::PathBuf> {
    let backup_dir = root.join("db_backups");
    if !backup_dir.exists() {
        fs::create_dir(&backup_dir)?;
    }
    if !backup_dir.is_dir() || backup_dir.canonicalize()? != backup_dir {
        return Err("redirected backup directory".into());
    }
    absent(&backup_dir.join("restore_pending.json"))?;
    Ok(backup_dir)
}

pub(super) fn prepare_snapshot(
    root: &Path,
    timestamp: &str,
    lease: &File,
    monitor: bool,
) -> Result<()> {
    // The common writer lease is already held. A dead updater releases
    // its OS locks but must not silently release a pending source fence.
    absent(&root.join(".fuul-managed-update-pending"))?;
    absent(&root.join(".fuul-checkpoint-projection"))?;
    absent(&root.join(".fuul_restore_txn"))?;
    let backup_dir = backup_directory(root)?;
    // Recover the previously backed-up monitor transaction before taking a new snapshot.
    source_monitor::recover_pending(root, lease)?;
    let nonce = SystemTime::now().duration_since(UNIX_EPOCH)?.as_nanos();
    let unique = format!("{}_{}", std::process::id(), nonce);
    let stage = root.with_file_name(format!("fuul-write-stage-{unique}"));
    let backup = if monitor {
        backup_dir.join(format!("db_monitor_v1_{nonce}_{}.zip", std::process::id()))
    } else {
        backup_dir.join(format!("db_m08_{unique}.zip"))
    };
    let reason = if monitor { "source_monitor" } else { "startup" };
    let result = archive::create_backup(root, &stage, &backup, reason, timestamp, timestamp)?;
    if result["manifest"]["database_count"].as_u64().unwrap_or(0) == 0
        || !result["cleanup_warning"].is_null()
        || archive::verify_archive(&backup)? != result["manifest"]
    {
        return Err("verified startup snapshot required".into());
    }
    if monitor {
        monitor_backup::rotate(&backup_dir, &backup)?;
    }
    Ok(())
}

pub(super) fn writes_available(root: &Path) -> bool {
    matches!(glossary_ops::manual_pending(root), Ok(false))
        && matches!(monitor_journal::pending(root), Ok(false))
}
