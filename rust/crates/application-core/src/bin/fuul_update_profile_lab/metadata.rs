//! Explicit closed-profile metadata checkpoint, never an in-place restore.
//! Private disposable roots only; no browser cookies or arbitrary file glob.
use super::scope::Scope;
use fuul_storage_core::{snapshot, Result};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::fs::{self, File, OpenOptions};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};

const FIXED: &[&str] = &[
    "gemini/settings.json",
    "ui_preferences.json",
    "config_lxml_parser.json",
];
const PROJECT_FILES: &[&str] = &[
    "translation_map.json",
    "project_glossary.json",
    "glossary_generation_map.json",
    "glossary_versions.json",
    "queue_snapshot.db",
];
const MAX_FILE: u64 = 64 * 1024 * 1024;
const MAX_TOTAL: u64 = 256 * 1024 * 1024;
const MAX_ARCHIVE: u64 = 1024 * 1024 * 1024;
const MAX_FILES: usize = 1024;

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Record {
    pub(super) size: u64,
    pub(super) sha256: String,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Manifest {
    schema: u32,
    database_archive: Record,
    files: BTreeMap<String, Record>,
}

fn project_name(name: &str) -> bool {
    name.starts_with("project_")
        && name.len() > 8
        && name
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
}

fn allowed(path: &str) -> bool {
    if FIXED.contains(&path) {
        return true;
    }
    let parts: Vec<_> = path.split('/').collect();
    matches!(parts.as_slice(), ["gemini", "projects", name, file]
        if project_name(name) && PROJECT_FILES.contains(file))
}

fn add_if_present(root: &Path, rel: String, paths: &mut Vec<String>) -> Result<()> {
    match fs::symlink_metadata(root.join(&rel)) {
        Ok(meta) if meta.is_file() && !meta.file_type().is_symlink() => paths.push(rel),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => {}
        Err(error) => return Err(error.into()),
        Ok(_) => return Err("HOLD: nonregular checkpoint metadata".into()),
    }
    Ok(())
}

fn inventory(root: &Path) -> Result<Vec<String>> {
    let mut paths = Vec::new();
    for rel in FIXED {
        add_if_present(root, (*rel).into(), &mut paths)?;
    }
    let projects = root.join("gemini/projects");
    if projects.is_dir() {
        for entry in fs::read_dir(projects)? {
            let entry = entry?;
            let name = entry.file_name();
            let name = name.to_str().ok_or("non-Unicode project directory")?;
            if !project_name(name) || !entry.file_type()?.is_dir() {
                continue;
            }
            for file in PROJECT_FILES {
                add_if_present(root, format!("gemini/projects/{name}/{file}"), &mut paths)?;
            }
        }
    }
    if paths.len() > MAX_FILES {
        return Err("HOLD: checkpoint metadata inventory exceeds limit".into());
    }
    paths.sort();
    Ok(paths)
}

// Stream bounded bytes; the private profile lease and closed writers are
// preconditions. Never accept a path supplied by a caller or follow a link.
fn transfer(path: &Path, mut output: impl Write, limit: u64) -> Result<Record> {
    let meta = fs::symlink_metadata(path)?;
    if !meta.is_file() || meta.file_type().is_symlink() || meta.len() > limit {
        return Err("HOLD: checkpoint file outside size or path budget".into());
    }
    let mut input = File::open(path)?;
    let mut buffer = vec![0u8; 64 * 1024];
    let mut hash = Sha256::new();
    let mut size = 0u64;
    loop {
        let count = input.read(&mut buffer)?;
        if count == 0 {
            break;
        }
        size += count as u64;
        if size > limit {
            return Err("HOLD: checkpoint file grew beyond budget".into());
        }
        hash.update(&buffer[..count]);
        output.write_all(&buffer[..count])?;
    }
    if size != meta.len() {
        return Err("HOLD: checkpoint file changed while reading".into());
    }
    Ok(Record {
        size,
        sha256: format!("{:x}", hash.finalize()),
    })
}

pub(super) fn digest(path: &Path, limit: u64) -> Result<Record> {
    transfer(path, std::io::sink(), limit)
}

fn copy_new(source: &Path, target: &Path, limit: u64) -> Result<Record> {
    fs::create_dir_all(target.parent().ok_or("missing checkpoint parent")?)?;
    let mut output = OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(target)?;
    let record = transfer(source, &mut output, limit)?;
    output.sync_all()?;
    drop(output);
    if digest(target, limit)? != record {
        return Err("HOLD: copied metadata digest differs".into());
    }
    Ok(record)
}

pub(super) fn archive(scope: &Scope) -> PathBuf {
    scope.data.join(format!(
        "db_backups/db_m10_writable_twin{}.zip",
        scope.suffix()
    ))
}

pub(super) fn checkpoint_dir(scope: &Scope) -> PathBuf {
    scope
        .data
        .join(format!("db_backups/m10-profile-files{}", scope.suffix()))
}

fn check_queue(path: &Path) -> Result<()> {
    if path.extension().and_then(|ext| ext.to_str()) == Some("db") {
        snapshot::verify_closed_database(path)?;
    }
    Ok(())
}

fn source_records(root: &Path, paths: &[String]) -> Result<BTreeMap<String, Record>> {
    let mut files = BTreeMap::new();
    let mut total = 0u64;
    for rel in paths {
        let path = root.join(rel);
        check_queue(&path)?;
        let record = digest(&path, MAX_FILE)?;
        total += record.size;
        if total > MAX_TOTAL {
            return Err("HOLD: total metadata checkpoint exceeds limit".into());
        }
        files.insert(rel.clone(), record);
    }
    Ok(files)
}

pub(super) fn capture(scope: &Scope) -> Result<Value> {
    let paths = inventory(&scope.data)?;
    let files = source_records(&scope.data, &paths)?;
    let target = checkpoint_dir(scope);
    fs::create_dir(&target)?;
    let payload = target.join("files");
    fs::create_dir(&payload)?;
    for (rel, record) in &files {
        if copy_new(&scope.data.join(rel), &payload.join(rel), MAX_FILE)? != *record {
            return Err("HOLD: live metadata changed during checkpoint".into());
        }
    }
    if inventory(&scope.data)? != paths || source_records(&scope.data, &paths)? != files {
        return Err("HOLD: live metadata inventory or digest changed".into());
    }
    let manifest = Manifest {
        schema: 1,
        database_archive: digest(&archive(scope), MAX_ARCHIVE)?,
        files,
    };
    let mut output = OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(target.join("manifest.json"))?;
    output.write_all(&serde_json::to_vec(&manifest)?)?;
    output.sync_all()?;
    Ok(json!({
        "metadata_files":manifest.files.len(),"checkpoint_complete":true
    }))
}

fn verified(scope: &Scope) -> Result<Manifest> {
    let root = checkpoint_dir(scope);
    let path = root.join("manifest.json");
    let mut bytes = Vec::new();
    File::open(&path)?
        .take(1024 * 1024 + 1)
        .read_to_end(&mut bytes)?;
    if bytes.len() > 1024 * 1024 {
        return Err("HOLD: oversized metadata manifest".into());
    }
    let manifest: Manifest = serde_json::from_slice(&bytes)?;
    if manifest.schema != 1
        || manifest.files.len() > MAX_FILES
        || digest(&archive(scope), MAX_ARCHIVE)? != manifest.database_archive
    {
        return Err("HOLD: metadata checkpoint or DB archive identity differs".into());
    }
    let mut total = 0u64;
    for (rel, record) in &manifest.files {
        if !allowed(rel) || record.size > MAX_FILE {
            return Err("HOLD: invalid metadata checkpoint path or size".into());
        }
        total += record.size;
        let path = root.join("files").join(rel);
        if total > MAX_TOTAL || digest(&path, MAX_FILE)? != *record {
            return Err("HOLD: metadata checkpoint digest differs".into());
        }
        check_queue(&path)?;
    }
    Ok(manifest)
}

pub(super) fn verify(scope: &Scope) -> Result<()> {
    verified(scope).map(|_| ())
}

pub(super) fn verify_live(scope: &Scope) -> Result<()> {
    let manifest = verified(scope)?;
    if source_records(&scope.data, &inventory(&scope.data)?)? != manifest.files {
        return Err("HOLD: live metadata differs from checkpoint".into());
    }
    Ok(())
}

pub(super) fn database_records(scope: &Scope) -> Result<BTreeMap<String, Record>> {
    let mut records = BTreeMap::new();
    for (name, path) in snapshot::discover_databases(&scope.data)? {
        snapshot::verify_closed_database(&path)
            .map_err(|error| format!("closed database {name}: {error}"))?;
        records.insert(name, digest(&path, MAX_ARCHIVE)?);
    }
    Ok(records)
}

// Only the confirmed session return path may settle a WAL. The ordinary
// checkpoint, release reconciliation and preflight remain strictly sidecar-free.
pub(super) fn settle_session(scope: &Scope) -> Result<()> {
    for (name, path) in snapshot::discover_databases(&scope.data)? {
        fuul_storage_core::session_close::settle_closed_session(&path)
            .map_err(|error| format!("joined session database {name}: {error}"))?;
    }
    Ok(())
}

pub(super) fn restore_preview(scope: &Scope) -> Result<Value> {
    scope.validate_recovery_paths()?;
    let manifest = verified(scope)?;
    let destination = scope.install.join(".fuul-recovered-profile-files");
    fs::create_dir(&destination)?;
    for (rel, record) in &manifest.files {
        let source = checkpoint_dir(scope).join("files").join(rel);
        if copy_new(&source, &destination.join(rel), MAX_FILE)? != *record {
            return Err("HOLD: recovered metadata digest differs".into());
        }
    }
    Ok(json!({
        "outcome":"verified_metadata_preview","files":manifest.files.len(),
        "destination":destination,"live_metadata_replaced":false,
        "production_authority":false,"install_supported":false
    }))
}
