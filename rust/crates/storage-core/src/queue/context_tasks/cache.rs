//! Original per-chapter JSON cache and advisory conflict registry.
use crate::{settings_io, Result};
use fuul_source_core::chapter_context as c;
use serde_json::{json, Value};
use std::{
    fs,
    path::{Path, PathBuf},
};

fn regular(path: &Path) -> Result<bool> {
    match fs::symlink_metadata(path) {
        Ok(meta) if meta.is_file() && !meta.file_type().is_symlink() => Ok(true),
        Ok(_) => Err("expected regular chapter context file".into()),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(false),
        Err(error) => Err(error.into()),
    }
}

fn filename(project: &Path, chapter: &str, create: bool) -> Result<PathBuf> {
    if chapter.is_empty() {
        return Err("empty context chapter".into());
    }
    let dir = project.canonicalize()?.join("chapter_context");
    match fs::symlink_metadata(&dir) {
        Ok(meta) if meta.is_dir() && !meta.file_type().is_symlink() => {}
        Ok(_) => return Err("invalid chapter context directory".into()),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
            if create {
                fs::create_dir(&dir)?;
            }
        }
        Err(error) => return Err(error.into()),
    }
    let digest = c::sha(&chapter.replace('\\', "/"));
    Ok(dir.join(format!("{}.json", &digest[..24])))
}

pub fn load_chapter_context(project: &Path, chapter: &str) -> Result<Option<Value>> {
    let path = filename(project, chapter, false)?;
    if !regular(&path)? {
        return Ok(None);
    }
    let bytes = fs::read(&path)?;
    let Ok(value) = serde_json::from_slice::<Value>(&bytes) else {
        return Ok(None);
    };
    if value["chapter_path"].as_str().map(|s| s.replace('\\', "/"))
        != Some(chapter.replace('\\', "/"))
    {
        return Ok(None);
    }
    Ok(Some(value))
}

pub(super) fn write(project: &Path, chapter: &str, snapshot: &Value) -> Result<()> {
    let path = filename(project, chapter, true)?;
    regular(&path)?;
    if snapshot["chapter_path"] != chapter {
        return Err("context filename and snapshot scope mismatch".into());
    }
    settings_io::write(&path, snapshot)?;
    Ok(())
}

pub(super) fn conflicts(
    project: &Path,
    chapter: &str,
    snapshot: &Value,
    rows: &[Value],
    now: f64,
) -> Result<()> {
    let path = project
        .canonicalize()?
        .join("chapter_context_conflicts.json");
    regular(&path)?;
    let _lock = settings_io::lock(&path)?;
    let mut registry = if regular(&path)? {
        serde_json::from_slice::<Value>(&fs::read(&path)?)?
    } else {
        json!({"schema_version":1,"chapters":{}})
    };
    if registry["schema_version"] != 1 || !registry["chapters"].is_object() {
        return Err("invalid chapter context conflict registry".into());
    }
    registry["updated_at"] = json!(now);
    registry["chapters"][chapter] = json!({
        "context_fingerprint":snapshot["context_fingerprint"],
        "glossary_fingerprint":snapshot["glossary_fingerprint"],
        "conflict_fingerprint":c::conflict_fingerprint(&json!(rows)),
        "conflict_count":rows.len(),"conflicts":rows,"updated_at":now
    });
    settings_io::write(&path, &registry)?;
    Ok(())
}
