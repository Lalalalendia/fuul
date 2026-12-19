//! Copy a closed legacy profile and verify the private copy before admission.
#[path = "copy_workspace/journals.rs"]
mod journals;

use super::paths::{directory, ordinary, private_directory, NAME, READY, READY_BYTES};

use fuul_storage_core::{project_store::ProjectStore, snapshot, Result};
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::fs::{self, File, OpenOptions};
use std::io::{self, Read, Write};
use std::path::{Path, PathBuf};

type Inventory = BTreeMap<PathBuf, u64>;

fn source_root(selected: &Path) -> Result<PathBuf> {
    let root = directory(selected)?;
    let root = if root.join("projects.sqlite3").is_file() {
        root
    } else {
        directory(&root.join("data"))?
    };
    if !ordinary(&root.join("projects.sqlite3"))?.is_file() {
        return Err("The selected directory has no projects.sqlite3".into());
    }
    Ok(root)
}

pub(super) fn check_journals(database: &Path) -> Result<()> {
    for suffix in ["-wal", "-shm", "-journal"] {
        let mut path = database.as_os_str().to_os_string();
        path.push(suffix);
        match fs::symlink_metadata(PathBuf::from(path)) {
            Ok(_) => return journals::preflight(database),
            Err(error) if error.kind() == io::ErrorKind::NotFound => {}
            Err(error) => return Err(error.into()),
        }
    }
    Ok(())
}

fn absent(path: &Path) -> Result<()> {
    match fs::symlink_metadata(path) {
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(()),
        Err(error) => Err(error.into()),
        Ok(_) => {
            Err("Close the old application and resolve pending recovery before importing".into())
        }
    }
}

fn reject_pending(root: &Path) -> Result<()> {
    for name in [
        ".legacy_import_pending.json",
        ".fuul_restore_txn",
        ".fuul_glossary_txn.json",
        ".fuul-managed-update-pending",
        ".fuul-checkpoint-projection",
        ".fuul-test-profile",
        ".fuul-managed-profile",
        ".fuul-live-profile",
        READY,
        "db_backups/restore_pending.json",
    ] {
        absent(&root.join(name))?;
    }
    Ok(())
}

// The frozen Python import leaves these historical artifacts at the original
// location. Live project files, settings, source documents and maps remain.
fn history(relative: &Path) -> bool {
    let parts: Vec<_> = relative
        .iter()
        .map(|part| part.to_string_lossy().to_lowercase())
        .collect();
    let Some(top) = parts.first() else {
        return false;
    };
    top == "db_backups"
        || top.starts_with("db_backup_")
        || top.starts_with("projects_corrupt_")
        || top.starts_with("diagnostics_corrupt_")
        || top.starts_with("projects_before_")
        || top.starts_with("projects_recovered")
        || top == "projects_final.sqlite3"
        || parts.last().is_some_and(|name| name.contains(".rejected."))
        || (parts.len() >= 4
            && top == "gemini"
            && parts[1] == "projects"
            && parts[3..].iter().any(|name| name == "diagnostics"))
}

fn inventory(root: &Path) -> Result<Inventory> {
    let mut files = Inventory::new();
    let mut folders = vec![PathBuf::new()];
    while let Some(folder) = folders.pop() {
        for entry in fs::read_dir(root.join(&folder))? {
            let entry = entry?;
            let relative = folder.join(entry.file_name());
            if history(&relative) {
                continue;
            }
            let meta = ordinary(&entry.path())?;
            if meta.is_dir() {
                folders.push(relative);
            } else {
                files.insert(relative, meta.len());
            }
        }
    }
    Ok(files)
}

fn digest(path: &Path) -> Result<[u8; 32]> {
    let mut file = File::open(path)?;
    let mut hash = Sha256::new();
    let mut buffer = vec![0; 1024 * 1024];
    loop {
        let read = file.read(&mut buffer)?;
        if read == 0 {
            break;
        }
        hash.update(&buffer[..read]);
    }
    Ok(hash.finalize().into())
}

fn copy_files(source: &Path, target: &Path, plan: &Inventory) -> Result<()> {
    for (relative, size) in plan {
        let input = source.join(relative);
        let output = target.join(relative);
        if !ordinary(&input)?.is_file() {
            return Err("Source changed during import".into());
        }
        fs::create_dir_all(output.parent().ok_or("Missing copy parent")?)?;
        let mut reader = File::open(input)?;
        let mut writer = OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(output)?;
        if io::copy(&mut reader, &mut writer)? != *size {
            return Err("Source changed during import".into());
        }
        writer.sync_all()?;
    }
    Ok(())
}

type Proof = BTreeMap<PathBuf, [u8; 32]>;

fn verify_raw(source: &Path, target: &Path, plan: &Inventory) -> Result<Proof> {
    reject_pending(source)?;
    if &inventory(source)? != plan || &inventory(target)? != plan {
        return Err("Source or copy inventory changed during import".into());
    }
    let mut proof = Proof::new();
    for relative in plan.keys() {
        let hash = digest(&source.join(relative))?;
        if hash != digest(&target.join(relative))? {
            return Err("Source or copy content changed during import".into());
        }
        proof.insert(relative.clone(), hash);
    }
    Ok(proof)
}

fn verify_copy(
    source: &Path,
    target: &Path,
    plan: &Inventory,
    proof: &Proof,
    recovered: &std::collections::BTreeSet<PathBuf>,
) -> Result<()> {
    // All SQLite validation happens in the private copy.
    drop(ProjectStore::open_existing(
        &target.join("projects.sqlite3"),
    )?);
    for (_, path) in snapshot::discover_databases(target)? {
        snapshot::verify_closed_database(&path)?;
    }
    reject_pending(source)?;
    let final_files = inventory(target)?;
    if &inventory(source)? != plan
        || final_files.len() != plan.keys().filter(|p| !journals::is_sidecar(p)).count()
    {
        return Err("Source or copy inventory changed during import".into());
    }
    for (relative, hash) in proof {
        if digest(&source.join(relative))? != *hash {
            return Err("Source content changed during import".into());
        }
        if journals::is_sidecar(relative) {
            if final_files.contains_key(relative) {
                return Err("Recovered copy still contains a SQLite journal".into());
            }
            continue;
        }
        if !final_files.contains_key(relative) {
            return Err("Imported file missing".into());
        }
        if !recovered.contains(relative) && digest(&target.join(relative))? != *hash {
            return Err("Copy content changed during import".into());
        }
    }
    Ok(())
}

fn write_marker(root: &Path, name: &str, body: &[u8]) -> Result<()> {
    let mut file = OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(root.join(name))?;
    file.write_all(body)?;
    file.sync_all()?;
    Ok(())
}

fn destination(source: &Path, requested: &Path) -> Result<PathBuf> {
    if !requested.is_absolute() || requested.file_name().and_then(|n| n.to_str()) != Some(NAME) {
        return Err("Expected a new local FUUL workspace directory".into());
    }
    let parent = directory(requested.parent().ok_or("Missing workspace parent")?)?;
    let target = parent.join(NAME);
    if target.starts_with(source) || source.starts_with(&target) {
        return Err("Source and destination must be separate directories".into());
    }
    Ok(target)
}

fn populate(source: &Path, target: &Path, plan: &Inventory) -> Result<()> {
    let recovered = journals::group(plan)?;
    copy_files(source, target, plan)?;
    let proof = verify_raw(source, target, plan)?;
    journals::recover(target, &recovered)?;
    verify_copy(source, target, plan, &proof, &recovered)?;
    fs::create_dir(target.join("db_backups"))?;
    write_marker(target, ".fuul-test-profile", b"disposable\n")?;
    write_marker(target, ".fuul-managed-profile", b"managed-disposable\n")?;
    // Only the final marker enables the ordinary GUI entrypoint. A process
    // interruption before this point leaves a non-openable partial copy.
    write_marker(target, READY, READY_BYTES)
}

pub(super) fn run(selected: &Path, requested: &Path) -> Result<()> {
    let source = source_root(selected)?;
    reject_pending(&source)?;
    let target = destination(&source, requested)?;
    let plan = inventory(&source)?;
    private_directory(&target)?;
    if let Err(error) = populate(&source, &target, &plan) {
        if fs::remove_dir_all(&target).is_err() {
            return Err(
                "Import failed; an incomplete local copy remains. Move that copy before retrying"
                    .into(),
            );
        }
        return Err(error);
    }
    Ok(())
}
