//! Read-only glossary display. Never repairs either original mirror.
use super::{files, mirror};
use crate::Result;
use fuul_source_core::chapter_numbers::card_read_model::sort_key;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    fs,
    io::ErrorKind,
    path::{Path, PathBuf},
};

const MAX_FILE_BYTES: u64 = 16 * 1024 * 1024;
pub(super) const JOURNAL: &str = ".fuul_glossary_txn.json";

pub(super) fn pending(root: &Path) -> Result<bool> {
    match fs::symlink_metadata(root.join(JOURNAL)) {
        Ok(meta) if meta.is_file() && !meta.file_type().is_symlink() => Ok(true),
        Ok(_) => Err("invalid manual glossary journal path".into()),
        Err(error) if error.kind() == ErrorKind::NotFound => Ok(false),
        Err(error) => Err(error.into()),
    }
}

fn directory_present(folder: &Path) -> Result<bool> {
    match fs::symlink_metadata(folder) {
        Ok(meta) if meta.is_dir() && !meta.file_type().is_symlink() => {
            if folder.canonicalize()? != folder {
                return Err("glossary directory alias".into());
            }
            Ok(true)
        }
        Ok(_) => Err("invalid glossary directory".into()),
        Err(error) if error.kind() == ErrorKind::NotFound => Ok(false),
        Err(error) => Err(error.into()),
    }
}

pub(super) fn file_present(file: &Path) -> Result<bool> {
    match fs::symlink_metadata(file) {
        Ok(meta)
            if meta.is_file() && !meta.file_type().is_symlink() && meta.len() <= MAX_FILE_BYTES =>
        {
            if file.canonicalize()? != file {
                return Err("glossary file alias".into());
            }
            Ok(true)
        }
        Ok(_) => Err("invalid or oversized glossary file".into()),
        Err(error) if error.kind() == ErrorKind::NotFound => Ok(false),
        Err(error) => Err(error.into()),
    }
}

pub(super) fn folder(root: &Path, project: i64, create: bool) -> Result<Option<PathBuf>> {
    let mut folder = root.to_path_buf();
    for part in [
        "gemini".to_owned(),
        "projects".to_owned(),
        format!("project_{project}"),
    ] {
        folder.push(part);
        if !directory_present(&folder)? {
            if !create {
                return Ok(None);
            }
            fs::create_dir(&folder)?;
            if !directory_present(&folder)? {
                return Err("glossary directory unavailable".into());
            }
        }
    }
    Ok(Some(folder))
}

// Shared with the strict translation input; no directory creation in review.
pub(super) fn checked_folder(db: &Path, project: i64) -> Result<Option<PathBuf>> {
    let db = db.canonicalize()?;
    let root = db.parent().ok_or("missing profile root")?;
    folder(root, project, false)
}

pub(super) fn checked_rows(db: &Path, project: i64) -> Result<Vec<Value>> {
    let db = db.canonicalize()?;
    let root = db.parent().ok_or("missing profile root")?;
    if pending(root)? {
        return Err("manual glossary recovery required before translation review".into());
    }
    Ok(read_file(root, project)?.rows)
}

pub(super) fn digest(bytes: &[u8]) -> String {
    format!("{:x}", Sha256::digest(bytes))
}

pub(super) struct FileState {
    pub(super) rows: Vec<Value>,
    pub(super) hash: Option<String>,
}

pub(super) fn read_file(root: &Path, project: i64) -> Result<FileState> {
    if let Some(folder) = folder(root, project, false)? {
        let path = folder.join("project_glossary.json");
        if file_present(&path)? {
            let bytes = fs::read(path)?;
            if bytes.len() as u64 > MAX_FILE_BYTES {
                return Err("oversized glossary file".into());
            }
            let rows = files::parse_glossary(Some(serde_json::from_slice(&bytes)?))?;
            return Ok(FileState {
                rows,
                hash: Some(digest(&bytes)),
            });
        }
    }
    Ok(FileState {
        rows: Vec::new(),
        hash: None,
    })
}

pub(super) fn revision(project: i64, stored: &[Value], file: &FileState) -> Result<String> {
    let normalized = mirror::normalized(stored)?;
    mirror::normalized(&file.rows)?;
    Ok(digest(&serde_json::to_vec(&json!([
        project, normalized, file.hash
    ]))?))
}

pub(super) fn compatible(stored: &[Value], file: &FileState) -> bool {
    file.rows.is_empty()
        || stored.is_empty()
        || mirror::signature(stored) == mirror::signature(&file.rows)
}

fn display(rows: &[Value]) -> Vec<Value> {
    rows.iter()
        .filter_map(|row| {
            let original = row["original"].as_str()?.trim();
            if original.is_empty() {
                return None;
            }
            let rus = row
                .get("rus")
                .or_else(|| row.get("translation"))
                .and_then(Value::as_str)
                .unwrap_or("");
            let note = row["note"].as_str().unwrap_or("");
            Some(json!({
                "original":original,"rus":rus,"note":note,
                "sort_keys":[sort_key(original),sort_key(rus),sort_key(note)]
            }))
        })
        .collect()
}

fn signature(rows: &[Value]) -> Vec<[String; 3]> {
    let mut result = rows
        .iter()
        .map(|row| {
            ["original", "rus", "note"].map(|key| row[key].as_str().unwrap_or("").to_owned())
        })
        .collect::<Vec<_>>();
    result.sort();
    result
}

/// Call only after the account/project-scoped database snapshot succeeds.
pub(super) fn snapshot(db: &Path, project: i64, mirror: &[Value]) -> Value {
    let stored = display(mirror);
    let file = db.canonicalize().and_then(|path| {
        path.parent()
            .ok_or_else(|| std::io::Error::other("missing profile root"))
            .map(Path::to_path_buf)
    });
    let state = file
        .as_ref()
        .ok()
        .and_then(|root| read_file(root, project).ok());
    let (rows, origin, warning) = match &state {
        Some(file) if !file.rows.is_empty() => {
            let rows = display(&file.rows);
            let warning = if signature(&rows) == signature(&stored) {
                ""
            } else {
                "JSON и SQLite различаются; показан JSON, зеркала не изменены"
            };
            (rows, "json", warning)
        }
        Some(_) => (stored, "sqlite", ""),
        None => (
            stored,
            "sqlite",
            "JSON недоступен или повреждён; показано SQLite-зеркало без восстановления",
        ),
    };
    let token = state.as_ref().and_then(|state| {
        let root = file.as_ref().ok()?;
        if pending(root).ok()? || !compatible(mirror, state) {
            return None;
        }
        revision(project, mirror, state).ok()
    });
    json!({"rows":rows,"origin":origin,"warning":warning,"edit_revision":token})
}
