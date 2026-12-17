//! Explicit in-place admission. Never recursively copy the selected library.
use super::{copy_workspace::check_journals, paths::directory};
use fuul_storage_core::{project_store::ProjectStore, snapshot, workspace_profile, Result};
use std::{fs, path::Path};

fn absent(path: &Path) -> Result<()> {
    match fs::symlink_metadata(path) {
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(()),
        Err(error) => Err(error.into()),
        Ok(_) => Err(format!("Pending recovery requires review: {}", path.display()).into()),
    }
}

fn pending(root: &Path) -> Result<()> {
    for name in [
        ".legacy_import_pending.json",
        ".fuul_restore_txn",
        ".fuul-managed-update-pending",
        ".fuul-checkpoint-projection",
        "db_backups/restore_pending.json",
    ] {
        absent(&root.join(name))?;
    }
    if let Some(parent) = root.parent() {
        absent(&parent.join(".legacy_import_pending.json"))?;
    }
    Ok(())
}

fn verify_databases(root: &Path) -> Result<()> {
    for (relative, path) in snapshot::discover_databases(root)? {
        // The allowlist must not redirect a known DB or its journals outside
        // the selected profile. SQLite alone owns journal recovery.
        if root.join(&relative) != path || !super::paths::ordinary(&path)?.is_file() {
            return Err(format!("Redirected database: {relative}").into());
        }
        check_journals(&path).map_err(|error| format!("{relative}: {error}"))?;
        snapshot::verify_live_database(&path, true)
            .map_err(|error| format!("{relative}: {error}"))?;
    }
    drop(ProjectStore::open_existing(
        &root.join("projects.sqlite3"),
    )?);
    Ok(())
}

pub(super) fn attach(selected: &Path) -> Result<()> {
    let root = directory(selected)?;
    workspace_profile::check_candidate(&root)?;
    let _owner = workspace_profile::owner_lock(&root)?;
    let _writer = workspace_profile::live_writer_lock(&root)?;
    pending(&root)?;
    if !workspace_profile::is_live(&root)? {
        // New adoption checks all known SQLite stores once. Later writer
        // sessions continue to use existing-schema validation and locks.
        absent(&root.join(".fuul_glossary_txn.json"))?;
        verify_databases(&root)?;
        workspace_profile::admit(&root)?;
    } else {
        let database = root.join("projects.sqlite3");
        check_journals(&database)?;
        snapshot::verify_live_database(&database, false)?;
        drop(ProjectStore::open_existing(&database)?);
    }
    println!("Existing FUUL profile admitted; no library copy");
    Ok(())
}
