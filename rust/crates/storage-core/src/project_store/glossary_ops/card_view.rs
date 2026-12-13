//! Read-only glossary display. Never repairs either original mirror.
use super::files;
use crate::Result;
use fuul_source_core::chapter_numbers::card_read_model::sort_key;
use serde_json::{json, Value};
use std::{fs, io::ErrorKind, path::Path};

const MAX_FILE_BYTES: u64 = 16 * 1024 * 1024;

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

pub(super) fn checked_folder(db: &Path, project: i64) -> Result<Option<std::path::PathBuf>> {
    let db = db.canonicalize()?;
    let root = db.parent().ok_or("missing profile root")?;
    let mut folder = root.to_path_buf();
    for part in [
        "gemini".to_owned(),
        "projects".to_owned(),
        format!("project_{project}"),
    ] {
        folder.push(part);
        if !directory_present(&folder)? {
            return Ok(None);
        }
    }
    Ok(Some(folder))
}

pub(super) fn checked_rows(db: &Path, project: i64) -> Result<Vec<Value>> {
    let Some(folder) = checked_folder(db, project)? else {
        return Ok(Vec::new());
    };
    if file_present(&folder.join("project_glossary.json"))? {
        files::glossary(&folder)
    } else {
        Ok(Vec::new())
    }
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
    let (rows, origin, warning) = match checked_rows(db, project) {
        Ok(file) if !file.is_empty() => {
            let rows = display(&file);
            let warning = if signature(&rows) == signature(&stored) {
                ""
            } else {
                "JSON и SQLite различаются; показан JSON, зеркала не изменены"
            };
            (rows, "json", warning)
        }
        Ok(_) => (stored, "sqlite", ""),
        Err(_) => (
            stored,
            "sqlite",
            "JSON недоступен или повреждён; показано SQLite-зеркало без восстановления",
        ),
    };
    json!({"rows":rows,"origin":origin,"warning":warning})
}
