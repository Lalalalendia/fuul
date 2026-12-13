//! Import a verified job revision into the original project-wide quality store.
//! The caller holds the project DB transaction and disposable profile lease.
use super::{regular, PreparedTranslation};
use crate::{
    quality_store::{AuditSnapshot, QualityStore, Revision},
    Result,
};
use fuul_source_core::publish_text;
use std::{
    fs,
    path::{Path, PathBuf},
};

fn directory(path: &Path) -> Result<()> {
    match fs::symlink_metadata(path) {
        Ok(meta) if meta.is_dir() && !meta.file_type().is_symlink() => {}
        Ok(_) => return Err("invalid project quality directory".into()),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => fs::create_dir(path)?,
        Err(error) => return Err(error.into()),
    }
    if path.canonicalize()? != path {
        return Err("redirected project quality directory".into());
    }
    Ok(())
}

fn project_folder(root: &Path, project: i64) -> Result<PathBuf> {
    let mut folder = root.to_owned();
    for component in ["gemini", "projects", &format!("project_{project}")] {
        folder.push(component);
        directory(&folder)?;
    }
    for name in [
        "translation_quality.sqlite",
        "translation_quality.sqlite-wal",
        "translation_quality.sqlite-shm",
        "translation_quality.sqlite-journal",
    ] {
        let path = folder.join(name);
        match fs::symlink_metadata(&path) {
            Ok(_) => regular(&path)?,
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => {}
            Err(error) => return Err(error.into()),
        }
    }
    Ok(folder)
}

fn required<'a>(row: &'a serde_json::Value, key: &str) -> Result<&'a str> {
    row[key]
        .as_str()
        .ok_or_else(|| format!("missing {key}").into())
}

pub(super) fn register(
    root: &Path,
    project: i64,
    item: &PreparedTranslation,
    accepted: &AuditSnapshot,
) -> Result<i64> {
    let row = accepted.row();
    let translated = required(row, "translated_content")?;
    let (cleaned, _, _) = publish_text::remove_duplicate(translated);
    if item.revision_id != accepted.revision_id()
        || row["quality_status"] != "deterministic_accepted"
        || accepted.provenance().is_empty()
        || item.html != cleaned
        || item.text != publish_text::translated_body_text(&cleaned)
    {
        return Err("invalid accepted quality revision".into());
    }
    let folder = project_folder(root, project)?;
    let mut store = QualityStore::open(&folder)?;
    let revision = store.record_revision(Revision {
        original_path: required(row, "original_path")?,
        source: required(row, "source_content")?,
        translated,
        suffix: required(row, "version_suffix")?,
        provider: row["provider_id"].as_str(),
        document: None,
        provenance: accepted.provenance(),
        quality_status: "deterministic_accepted",
        now: row["created_at"].as_f64().ok_or("missing revision time")?,
    })?;
    let saved = store
        .audit_snapshot(revision)?
        .ok_or("missing project quality revision")?;
    if saved.row()["document_id"] != row["document_id"]
        || saved.row()["translation_hash"] != row["translation_hash"]
        || saved.row()["quality_status"] != "deterministic_accepted"
        || saved.provenance().len() != accepted.provenance().len()
    {
        return Err("project quality revision differs".into());
    }
    // A failure in the subsequent project DB transaction can retain an
    // unreferenced immutable quality revision, never a false saved chapter.
    Ok(revision)
}
