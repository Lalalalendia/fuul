//! Native ZIP v1 packaging. No restoration or automatic retention.
use crate::{
    snapshot::{discover_databases, stage_closed_databases, stage_databases},
    Result,
};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    collections::BTreeSet,
    fs::{self, File, OpenOptions},
    io::{Read, Write},
    path::{Path, PathBuf},
    time::UNIX_EPOCH,
};
use zip::{write::SimpleFileOptions, CompressionMethod, ZipArchive, ZipWriter};

const MANIFEST_LIMIT: u64 = 8 * 1024 * 1024;
const BLOCK: usize = 1024 * 1024;

fn compression_level(reason: &str) -> i64 {
    match reason.trim().to_ascii_lowercase().as_str() {
        "startup" | "periodic" | "source_monitor" => 1,
        _ => 6,
    }
}
fn file_signature(path: &Path) -> Result<Value> {
    let metadata = match fs::metadata(path) {
        Ok(value) => value,
        Err(_) => return Ok(json!({"size":-1,"mtime_ns":-1})),
    };
    let modified = metadata.modified()?;
    let nanos = match modified.duration_since(UNIX_EPOCH) {
        Ok(value) => i64::try_from(value.as_nanos())?,
        Err(value) => -i64::try_from(value.duration().as_nanos())?,
    };
    Ok(json!({"size":metadata.len(),"mtime_ns":nanos}))
}
pub fn source_signature(data_dir: &Path) -> Result<Value> {
    let mut entries = Vec::new();
    for (rel, path) in discover_databases(data_dir)? {
        let mut item = json!({"path":rel,"db":file_signature(&path)?});
        let mut wal = path.as_os_str().to_os_string();
        wal.push("-wal");
        let wal = PathBuf::from(wal);
        if wal.exists() {
            item["wal"] = file_signature(&wal)?;
        }
        entries.push(item);
    }
    Ok(json!({"databases":entries}))
}
fn checked_rel(rel: &str) -> Result<&str> {
    if rel.is_empty()
        || rel.contains('\\')
        || rel.contains(':')
        || rel.contains('\0')
        || rel
            .split('/')
            .any(|p| p.is_empty() || p == "." || p == "..")
    {
        return Err("unsafe relative database path".into());
    }
    Ok(rel)
}
pub(crate) fn entries(manifest: &Value) -> Result<&Vec<Value>> {
    manifest
        .get("databases")
        .and_then(Value::as_array)
        .ok_or_else(|| "missing databases array".into())
}
pub(crate) fn entry_path(entry: &Value) -> Result<&str> {
    checked_rel(
        entry
            .get("path")
            .and_then(Value::as_str)
            .ok_or("missing database path")?,
    )
}
pub(crate) fn entry_size(entry: &Value) -> Result<u64> {
    entry
        .get("size")
        .and_then(Value::as_u64)
        .ok_or_else(|| "invalid database size".into())
}
pub(crate) fn entry_hash(entry: &Value) -> Result<&str> {
    let value = entry
        .get("sha256")
        .and_then(Value::as_str)
        .ok_or("missing database SHA256")?;
    if value.len() != 64
        || !value
            .bytes()
            .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
    {
        return Err("invalid database SHA256".into());
    }
    Ok(value)
}
pub(crate) fn hash_stream<R: Read, W: Write>(
    mut source: R,
    mut target: W,
    expected: u64,
) -> Result<String> {
    let mut digest = Sha256::new();
    let mut total = 0u64;
    let mut buffer = vec![0u8; BLOCK];
    loop {
        let count = source.read(&mut buffer)?;
        if count == 0 {
            break;
        }
        total = total
            .checked_add(count as u64)
            .ok_or("database size overflow")?;
        if total > expected {
            return Err("database exceeds declared size".into());
        }
        target.write_all(&buffer[..count])?;
        digest.update(&buffer[..count]);
    }
    if total != expected {
        return Err("database size mismatch".into());
    }
    Ok(format!("{:x}", digest.finalize()))
}

/// Validate a canonical Python v1 archive without extracting it.
/// Hash verification is NOT SQLite integrity checking of third-party payloads.
pub fn verify_archive(path: &Path) -> Result<Value> {
    let mut archive = ZipArchive::new(File::open(path)?)?;
    let mut names = BTreeSet::new();
    for i in 0..archive.len() {
        let member = archive.by_index(i)?;
        if member.is_dir() || !names.insert(member.name().to_owned()) {
            return Err("unexpected directory or duplicate ZIP member".into());
        }
    }
    let manifest: Value = {
        let member = archive.by_name("manifest.json")?;
        if member.size() > MANIFEST_LIMIT {
            return Err("manifest too large".into());
        }
        let mut text = Vec::new();
        member.take(MANIFEST_LIMIT + 1).read_to_end(&mut text)?;
        if text.len() as u64 > MANIFEST_LIMIT {
            return Err("manifest too large".into());
        }
        serde_json::from_slice(&text)?
    };
    if manifest["format_version"].as_u64() != Some(1) {
        return Err("unsupported backup format".into());
    }
    let items = entries(&manifest)?;
    if items.is_empty() || manifest["database_count"].as_u64() != Some(items.len() as u64) {
        return Err("invalid database count".into());
    }
    verify_database_members(&mut archive, &manifest, items, names)?;
    Ok(manifest)
}
fn verify_database_members(
    archive: &mut ZipArchive<File>,
    manifest: &Value,
    items: &[Value],
    names: BTreeSet<String>,
) -> Result<()> {
    let mut expected = BTreeSet::from(["manifest.json".to_owned()]);
    let mut folded = BTreeSet::new();
    let mut total = 0u64;
    for entry in items {
        let rel = entry_path(entry)?;
        if !folded.insert(rel.to_lowercase()) {
            return Err("duplicate database path".into());
        }
        let name = format!("files/{rel}");
        if !expected.insert(name.clone()) {
            return Err("duplicate database member".into());
        }
        let size = entry_size(entry)?;
        total = total.checked_add(size).ok_or("backup size overflow")?;
        if entry["quick_check"].as_str() != Some("ok") {
            return Err("invalid snapshot quick_check marker".into());
        }
        let member = archive.by_name(&name)?;
        if member.size() != size {
            return Err("ZIP database size mismatch".into());
        }
        if hash_stream(member, std::io::sink(), size)? != entry_hash(entry)? {
            return Err("ZIP database SHA256 mismatch".into());
        }
    }
    if names != expected || manifest["total_bytes"].as_u64() != Some(total) {
        return Err("unexpected ZIP members or total size mismatch".into());
    }
    Ok(())
}

fn pack_stage(file: File, stage: &Path, manifest: &Value) -> Result<()> {
    let mut writer = ZipWriter::new(file);
    let options = SimpleFileOptions::default()
        .compression_method(CompressionMethod::Deflated)
        .compression_level(Some(compression_level(
            manifest["reason"].as_str().ok_or("missing reason")?,
        )))
        .large_file(true);
    for entry in entries(manifest)? {
        let rel = entry_path(entry)?;
        writer.start_file(format!("files/{rel}"), options)?;
        let source = File::open(stage.join("files").join(rel))?;
        let actual = hash_stream(source, &mut writer, entry_size(entry)?)?;
        if actual != entry_hash(entry)? {
            return Err("staged database changed during packing".into());
        }
    }
    writer.start_file("manifest.json", options)?;
    let data = serde_json::to_vec_pretty(manifest)?;
    if data.len() as u64 > MANIFEST_LIMIT {
        return Err("manifest too large".into());
    }
    writer.write_all(&data)?;
    writer.finish()?.sync_all()?;
    Ok(())
}
fn archive_destination(data_dir: &Path, destination: &Path) -> Result<PathBuf> {
    let root = data_dir.canonicalize()?;
    let backup_dir = root.join("db_backups");
    if backup_dir.canonicalize()? != backup_dir {
        return Err("redirected backup directory".into());
    }
    let parent = destination
        .parent()
        .ok_or("archive has no parent")?
        .canonicalize()?;
    if parent != backup_dir {
        return Err("archive must be directly inside db_backups".into());
    }
    let name = destination
        .file_name()
        .and_then(|s| s.to_str())
        .ok_or("invalid archive name")?;
    if !name.starts_with("db_")
        || !name.ends_with(".zip")
        || name.contains(':')
        || name.contains('\\')
    {
        return Err("invalid backup archive name".into());
    }
    Ok(parent.join(name))
}

fn publish_archive(stage: &Path, tmp: &Path, destination: &Path, manifest: Value) -> Result<Value> {
    let file = OpenOptions::new()
        .read(true)
        .write(true)
        .create_new(true)
        .open(tmp)?;
    let packed = (|| -> Result<()> {
        pack_stage(file, stage, &manifest)?;
        if verify_archive(tmp)? != manifest {
            return Err("archive manifest round-trip mismatch".into());
        }
        fs::hard_link(tmp, destination)?;
        Ok(())
    })();
    let cleanup = fs::remove_file(tmp);
    if let Err(error) = packed {
        if let Err(cleanup_error) = cleanup {
            return Err(
                format!("{error}; temporary archive cleanup failed: {cleanup_error}").into(),
            );
        }
        return Err(error);
    }
    let warning = cleanup
        .err()
        .map(|e| format!("temporary archive cleanup failed: {e}"));
    Ok(json!({"manifest":manifest,"cleanup_warning":warning}))
}

/// Caller owns the clock, unique archive name, private stage parent and lifecycle
/// serialization. Publish a new ZIP using a same-directory hard link, never
/// overwriting an existing archive. Unsupported filesystems fail closed.
pub fn create_backup(
    data_dir: &Path,
    stage: &Path,
    destination: &Path,
    reason: &str,
    created_at: &str,
    created_at_local: &str,
) -> Result<Value> {
    create_with(
        data_dir,
        stage,
        destination,
        reason,
        created_at,
        created_at_local,
        stage_databases,
    )
}

/// Offline variant: caller must hold all cooperative profile leases and
/// close all writers. Refuse existing SQLite sidecars; require unchanged
/// source bytes and a sidecar-free close. The ZIP format stays identical.
pub fn create_closed_backup(
    data_dir: &Path,
    stage: &Path,
    destination: &Path,
    reason: &str,
    created_at: &str,
    created_at_local: &str,
) -> Result<Value> {
    create_with(
        data_dir,
        stage,
        destination,
        reason,
        created_at,
        created_at_local,
        stage_closed_databases,
    )
}

fn create_with(
    data_dir: &Path,
    stage: &Path,
    destination: &Path,
    reason: &str,
    created_at: &str,
    created_at_local: &str,
    stage_snapshot: impl FnOnce(&Path, &Path) -> Result<Value>,
) -> Result<Value> {
    crate::monitor_journal::require_clear(data_dir)?;
    let signature = source_signature(data_dir)?;
    let source_items = entries(&signature)?;
    if source_items.is_empty() {
        return Ok(Value::Null);
    }
    if created_at.is_empty() || created_at_local.is_empty() {
        return Err("timestamps must be supplied by caller".into());
    }
    let destination = archive_destination(data_dir, destination)?;
    if destination.exists() {
        return Err("backup archive already exists".into());
    }
    let mut tmp = destination.as_os_str().to_os_string();
    tmp.push(".tmp");
    let tmp = PathBuf::from(tmp);
    if tmp.exists() {
        return Err("backup temporary archive already exists".into());
    }
    let report = stage_snapshot(data_dir, stage)?;
    if entries(&report)?.is_empty() {
        return Err("databases disappeared before snapshot".into());
    }
    let result = (|| -> Result<Value> {
        let snapshot_paths = entries(&report)?
            .iter()
            .map(entry_path)
            .collect::<Result<Vec<_>>>()?;
        let source_paths = source_items
            .iter()
            .map(entry_path)
            .collect::<Result<Vec<_>>>()?;
        if snapshot_paths != source_paths {
            return Err("database set changed during snapshot".into());
        }
        let mut manifest = report;
        manifest["format_version"] = json!(1);
        manifest["created_at"] = json!(created_at);
        manifest["created_at_local"] = json!(created_at_local);
        manifest["reason"] = json!(if reason.is_empty() { "manual" } else { reason });
        manifest["source_signature"] = signature.clone();
        publish_archive(stage, &tmp, &destination, manifest)
    })();
    let cleanup = fs::remove_dir_all(stage);
    match (result, cleanup) {
        (Ok(mut value), Err(error)) => {
            let previous = value["cleanup_warning"].as_str().unwrap_or("");
            value["cleanup_warning"] =
                json!(format!("{previous}; snapshot cleanup failed: {error}"));
            Ok(value)
        }
        (Err(error), Err(cleanup_error)) => {
            Err(format!("{error}; snapshot cleanup failed: {cleanup_error}").into())
        }
        (value, Ok(())) => value,
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn original_compression_policy() {
        for reason in ["startup", "periodic", " PERIODIC ", "source_monitor"] {
            assert_eq!(compression_level(reason), 1);
        }
        for reason in ["manual", "pre_restore", "pre_migration", ""] {
            assert_eq!(compression_level(reason), 6);
        }
    }
    #[test]
    fn rejects_noncanonical_relative_paths() {
        for path in [
            "", "/", "../a", "a/../b", "C:/a", "a\\b", "a//b", "./a", "a\0b",
        ] {
            assert!(checked_rel(path).is_err(), "{path:?}");
        }
        assert_eq!(
            checked_rel("gemini/projects/project_1/translation_quality.sqlite").unwrap(),
            "gemini/projects/project_1/translation_quality.sqlite"
        );
    }
    #[test]
    fn streamed_hash_checks_size() {
        let bytes = b"abc";
        assert_eq!(
            hash_stream(&bytes[..], std::io::sink(), 3).unwrap(),
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        );
        assert!(hash_stream(&bytes[..], std::io::sink(), 2).is_err());
        assert!(hash_stream(&bytes[..], std::io::sink(), 4).is_err());
    }
}
