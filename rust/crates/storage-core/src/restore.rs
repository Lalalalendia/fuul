//! Offline restore candidate. Caller must hold exclusive profile ownership:
//! all DB handles closed, no other process, no concurrent filesystem changes.
//! Process interruption recovery is not a power-loss durability guarantee.
use crate::{
    archive::{entries, entry_hash, entry_path, entry_size, hash_stream, verify_archive},
    snapshot::{quick_check, sha256_file},
    Result,
};
use rusqlite::{Connection, OpenFlags};
use serde_json::{json, Value};
use std::{
    collections::BTreeSet,
    fs::{self, File, OpenOptions},
    io::Write,
    path::{Path, PathBuf},
};
use zip::ZipArchive;

const TX: &str = ".fuul_restore_txn";
const FIXED: &[&str] = &[
    "projects.sqlite3",
    "erolate.sqlite3",
    "connected_network.sqlite3",
    "diagnostics.sqlite3",
    "source_parser/china_projects.db",
    "gemini/rpd_ledger.sqlite3",
];

fn allowed(rel: &str) -> bool {
    if FIXED.contains(&rel) {
        return true;
    }
    let parts: Vec<_> = rel.split('/').collect();
    parts.len() == 4
        && parts[0] == "gemini"
        && parts[1] == "projects"
        && parts[2].starts_with("project_")
        && parts[2].len() > 8
        && parts[2]
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
        && parts[3] == "translation_quality.sqlite"
}

// Reject symlinks and redirected existing paths, including parent junctions.
// The candidate requires the live destination directories already to exist.
fn checked(root: &Path, path: &Path) -> Result<Option<fs::Metadata>> {
    let parent = path.parent().ok_or("missing parent")?;
    if !parent.starts_with(root) || parent.canonicalize()? != parent {
        return Err("redirected or missing destination parent".into());
    }
    match fs::symlink_metadata(path) {
        Ok(meta)
            if meta.is_file() && !meta.file_type().is_symlink() && path.canonicalize()? == path =>
        {
            Ok(Some(meta))
        }
        Ok(_) => Err("nonregular or redirected destination".into()),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(None),
        Err(error) => Err(error.into()),
    }
}

fn hash_if_present(root: &Path, path: &Path) -> Result<Option<String>> {
    if checked(root, path)?.is_some() {
        Ok(Some(sha256_file(path)?))
    } else {
        Ok(None)
    }
}

fn reject_sidecars(root: &Path, target: &Path) -> Result<()> {
    for suffix in ["-wal", "-shm", "-journal"] {
        let mut name = target.as_os_str().to_os_string();
        name.push(suffix);
        if checked(root, &PathBuf::from(name))?.is_some() {
            return Err("SQLite sidecar present; close/checkpoint profile before restore".into());
        }
    }
    Ok(())
}

fn write_new(path: &Path, bytes: &[u8]) -> Result<()> {
    let mut file = OpenOptions::new().write(true).create_new(true).open(path)?;
    file.write_all(bytes)?;
    file.sync_all()?;
    Ok(())
}

fn mark(tx: &Path, name: &str) -> Result<()> {
    write_new(&tx.join(name), b"1\n")
}

fn marker(tx: &Path, name: &str) -> Result<bool> {
    let path = tx.join(name);
    if checked(tx, &path)?.is_none() {
        return Ok(false);
    }
    if fs::read(&path)? != b"1\n" {
        return Err("invalid recovery marker".into());
    }
    Ok(true)
}

fn plan_items(plan: &Value) -> Result<&Vec<Value>> {
    if plan["version"] != json!(1) {
        return Err("unknown restore journal version".into());
    }
    let items = plan["items"].as_array().ok_or("invalid restore plan")?;
    if items.is_empty() {
        return Err("empty restore plan".into());
    }
    let mut paths = BTreeSet::new();
    for item in items {
        let rel = entry_path(item)?;
        if !allowed(rel) || !paths.insert(rel.to_lowercase()) {
            return Err("invalid restore path set".into());
        }
        entry_hash(item)?;
        if !item["old_sha256"].is_null() {
            let hash = item["old_sha256"].as_str().ok_or("invalid old digest")?;
            if hash.len() != 64
                || !hash
                    .bytes()
                    .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
            {
                return Err("invalid old digest".into());
            }
        } else if item.get("old_sha256").is_none() {
            return Err("missing old digest".into());
        }
    }
    Ok(items)
}

fn tx_path(root: &Path) -> Result<PathBuf> {
    let tx = root.join(TX);
    if !tx.is_dir() || tx.canonicalize()? != tx {
        return Err("invalid recovery directory".into());
    }
    Ok(tx)
}

fn checked_archive(root: &Path, archive: &Path) -> Result<PathBuf> {
    let archive = archive.canonicalize()?;
    let backup_dir = root.join("db_backups");
    if backup_dir.canonicalize()? != backup_dir
        || archive.parent() != Some(backup_dir.as_path())
        || !archive
            .file_name()
            .and_then(|s| s.to_str())
            .is_some_and(|s| s.starts_with("db_") && s.ends_with(".zip"))
        || checked(root, &archive)?.is_none()
    {
        return Err("restore archive must be inside the existing db_backups directory".into());
    }
    Ok(archive)
}

fn prepare_plan(root: &Path, archive: &Path, manifest: &Value) -> Result<Value> {
    let mut items = Vec::new();
    for entry in entries(manifest)? {
        let rel = entry_path(entry)?;
        if !allowed(rel) {
            return Err("archive contains an unowned database".into());
        }
        let target = root.join(rel);
        reject_sidecars(root, &target)?;
        items.push(json!({"path":rel,"sha256":entry_hash(entry)?,
            "old_sha256":hash_if_present(root,&target)?}));
    }
    let plan =
        json!({"version":1,"items":items,"backup":archive.file_name().unwrap().to_string_lossy()});
    plan_items(&plan)?;
    Ok(plan)
}

fn stage_entry(zip: &mut ZipArchive<File>, tx: &Path, entry: &Value) -> Result<()> {
    let rel = entry_path(entry)?;
    let target = tx.join("new").join(rel);
    fs::create_dir_all(target.parent().unwrap())?;
    fs::create_dir_all(tx.join("old").join(rel).parent().unwrap())?;
    let mut file = OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(&target)?;
    let member = zip.by_name(&format!("files/{rel}"))?;
    if hash_stream(member, &mut file, entry_size(entry)?)? != entry_hash(entry)? {
        return Err("restore payload digest changed".into());
    }
    file.sync_all()?;
    drop(file);
    let conn = Connection::open_with_flags(&target, OpenFlags::SQLITE_OPEN_READ_ONLY)?;
    quick_check(&conn)?;
    conn.close().map_err(|(_, e)| e)?;
    reject_sidecars(tx, &target)?;
    if sha256_file(&target)? != entry_hash(entry)? {
        return Err("staged database changed".into());
    }
    Ok(())
}

fn stage_plan(tx: &Path, archive: &Path, manifest: &Value, plan: &Value) -> Result<()> {
    let mut zip = ZipArchive::new(File::open(archive)?)?;
    for entry in entries(manifest)? {
        stage_entry(&mut zip, tx, entry)?;
    }
    write_new(&tx.join("plan.json"), &serde_json::to_vec_pretty(plan)?)?;
    Ok(())
}

fn prepare(root: &Path, archive: &Path, max_bytes: u64) -> Result<Value> {
    let archive = checked_archive(root, archive)?;
    let manifest = verify_archive(&archive)?;
    if manifest["total_bytes"]
        .as_u64()
        .ok_or("invalid archive total")?
        > max_bytes
    {
        return Err("restore payload exceeds caller budget".into());
    }
    let plan = prepare_plan(root, &archive, &manifest)?;
    let tx = root.join(TX);
    fs::create_dir(&tx)?; // refuses existing transaction; never delete someone else's stage
    let staged = stage_plan(&tx, &archive, &manifest, &plan);
    if let Err(error) = staged {
        // This transaction directory was just created by this invocation and
        // applying has not started: no destination database was touched.
        if let Err(cleanup) = fs::remove_dir_all(&tx) {
            return Err(format!("{error}; preparation cleanup failed: {cleanup}").into());
        }
        return Err(error);
    }
    Ok(plan)
}

fn validate_rollback_item(root: &Path, tx: &Path, item: &Value) -> Result<()> {
    let rel = entry_path(item)?;
    let target = root.join(rel);
    reject_sidecars(root, &target)?;
    let live = hash_if_present(root, &target)?;
    let saved = hash_if_present(tx, &tx.join("old").join(rel))?;
    let original = item["old_sha256"].as_str();
    let new = entry_hash(item)?;
    match (original, saved.as_deref(), live.as_deref()) {
        (Some(old), Some(copy), current)
            if old == copy && (current.is_none() || current == Some(new)) =>
        {
            ()
        }
        (Some(old), None, Some(current)) if old == current => (),
        (None, None, current) if current.is_none() || current == Some(new) => (),
        _ => {
            return Err(format!(
                "ambiguous recovery state for {rel}; keep journal and block startup"
            )
            .into())
        }
    }
    Ok(())
}

fn rollback_item(root: &Path, tx: &Path, item: &Value) -> Result<()> {
    let rel = entry_path(item)?;
    let target = root.join(rel);
    let saved = tx.join("old").join(rel);
    if checked(tx, &saved)?.is_some() {
        if checked(root, &target)?.is_some() {
            fs::remove_file(&target)?;
        }
        fs::rename(&saved, &target)?;
    } else if item["old_sha256"].is_null() && checked(root, &target)?.is_some() {
        fs::remove_file(&target)?;
    }
    Ok(())
}

fn rollback(root: &Path, plan: &Value) -> Result<()> {
    let tx = tx_path(root)?;
    let items = plan_items(plan)?;
    // Validate the entire recovery set before modifying any destination.
    for item in items {
        validate_rollback_item(root, &tx, item)?;
    }
    for item in items.iter().rev() {
        rollback_item(root, &tx, item)?;
    }
    for item in items {
        let actual = hash_if_present(root, &root.join(entry_path(item)?))?;
        if actual.as_deref() != item["old_sha256"].as_str() {
            return Err("rollback digest mismatch".into());
        }
    }
    mark(&tx, "rolled_back")?;
    Ok(())
}

fn validate_live(root: &Path, item: &Value, message: &str) -> Result<()> {
    let rel = entry_path(item)?;
    let target = root.join(rel);
    reject_sidecars(root, &target)?;
    if hash_if_present(root, &target)?.as_deref() != item["old_sha256"].as_str() {
        return Err(message.to_owned().into());
    }
    Ok(())
}

fn apply_item(root: &Path, tx: &Path, item: &Value) -> Result<()> {
    let rel = entry_path(item)?;
    let target = root.join(rel);
    validate_live(root, item, "live data changed during restore")?;
    let staged = tx.join("new").join(rel);
    if hash_if_present(tx, &staged)?.as_deref() != Some(entry_hash(item)?) {
        return Err("staged payload changed".into());
    }
    if item["old_sha256"].is_string() {
        fs::rename(&target, tx.join("old").join(rel))?;
    }
    fs::rename(&staged, &target)?;
    Ok(())
}

fn apply_restore<F>(root: &Path, tx: &Path, items: &[Value], after_replace: &mut F) -> Result<()>
where
    F: FnMut(usize) -> Result<()>,
{
    for (index, item) in items.iter().enumerate() {
        apply_item(root, tx, item)?;
        after_replace(index + 1)?;
    }
    for item in items {
        if hash_if_present(root, &root.join(entry_path(item)?))?.as_deref()
            != Some(entry_hash(item)?)
        {
            return Err("installed database digest mismatch".into());
        }
    }
    mark(tx, "committed")?;
    Ok(())
}

/// Never remove the transaction directory automatically: on success it holds
/// the previous database files, on failure it preserves diagnostic evidence.
pub fn restore_offline<F>(
    data_dir: &Path,
    archive: &Path,
    max_bytes: u64,
    mut after_replace: F,
) -> Result<Value>
where
    F: FnMut(usize) -> Result<()>,
{
    let root = data_dir.canonicalize()?;
    crate::monitor_journal::require_clear(&root)?;
    let plan = prepare(&root, archive, max_bytes)?;
    let tx = tx_path(&root)?;
    let items = plan_items(&plan)?;
    for item in items {
        validate_live(
            &root,
            item,
            "live data changed before restore; preserve prepared journal",
        )?;
    }
    mark(&tx, "applying")?;
    let apply = apply_restore(&root, &tx, items, &mut after_replace);
    if let Err(error) = apply {
        if tx.join("committed").exists() {
            return Err(format!(
                "{error}; commit marker ambiguous; retain journal and block startup"
            )
            .into());
        }
        if let Err(recovery) = rollback(&root, &plan) {
            return Err(format!(
                "{error}; rollback failed: {recovery}; startup must remain blocked"
            )
            .into());
        }
        return Err(format!("{error}; all destination databases rolled back").into());
    }
    Ok(
        json!({"status":"COMMITTED","restored":items.iter().map(|i|i["path"].clone()).collect::<Vec<_>>(),
        "journal":TX}),
    )
}

fn read_recovery_plan(tx: &Path) -> Result<Value> {
    let path = tx.join("plan.json");
    if checked(tx, &path)?.is_none() || fs::metadata(&path)?.len() > 8 * 1024 * 1024 {
        return Err("missing or oversized recovery plan; block startup".into());
    }
    let plan: Value = serde_json::from_slice(&fs::read(path)?)?;
    Ok(plan)
}

fn validate_recovered(root: &Path, items: &[Value], committed: bool) -> Result<()> {
    for item in items {
        let target = root.join(entry_path(item)?);
        reject_sidecars(root, &target)?;
        let expected = if committed {
            Some(entry_hash(item)?)
        } else {
            item["old_sha256"].as_str()
        };
        if hash_if_present(root, &target)?.as_deref() != expected {
            return Err("journal and live database differ; block startup".into());
        }
    }
    Ok(())
}

/// Startup recovery must run under the same exclusive ownership precondition.
/// An interrupted apply is rolled back, never blindly resumed.
pub fn recover_offline(data_dir: &Path) -> Result<Value> {
    let root = data_dir.canonicalize()?;
    crate::monitor_journal::require_clear(&root)?;
    let tx = tx_path(&root)?;
    let plan = read_recovery_plan(&tx)?;
    let items = plan_items(&plan)?;
    let committed = marker(&tx, "committed")?;
    let rolled = marker(&tx, "rolled_back")?;
    let applying = marker(&tx, "applying")?;
    if committed && rolled || (committed || rolled) && !applying {
        return Err("contradictory recovery markers".into());
    }
    if committed || rolled || !applying {
        validate_recovered(&root, items, committed)?;
        return Ok(
            json!({"status":if committed {"COMMITTED"} else if rolled {"ROLLED_BACK"} else {"PREPARED_ONLY"},"journal":TX}),
        );
    }
    rollback(&root, &plan)?;
    Ok(json!({"status":"ROLLED_BACK","journal":TX}))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_owned_canonical_paths() {
        for rel in FIXED {
            assert!(allowed(rel));
        }
        assert!(allowed(
            "gemini/projects/project_001/translation_quality.sqlite"
        ));
        for rel in [
            "../projects.sqlite3",
            "other.sqlite3",
            "browser/History",
            "gemini/projects/project_1/queue_snapshot.db",
            "gemini/projects/project_../translation_quality.sqlite",
            "gemini/projects/project_/translation_quality.sqlite",
        ] {
            assert!(!allowed(rel), "{rel}");
        }
    }
}
