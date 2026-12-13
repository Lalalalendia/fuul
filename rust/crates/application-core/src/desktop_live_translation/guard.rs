//! Persistent no-repeat fence for the explicitly admitted live attempt.
use crate::database_translation::DatabaseChapterJob;
use fuul_storage_core::{project_store::fixture_write::ChapterIdentity, Result};
use serde_json::{json, Value};
use std::{
    fs::{self, OpenOptions},
    io::Write,
    path::{Path, PathBuf},
};

fn path(root: &Path, key: ChapterIdentity) -> PathBuf {
    root.join(format!(
        ".fuul-live-{}-{}-{}-{}.json",
        key.account, key.project, key.source, key.chapter
    ))
}

pub(super) fn absent(root: &Path, key: ChapterIdentity) -> Result<()> {
    match fs::symlink_metadata(path(root, key)) {
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(()),
        Err(error) => Err(error.into()),
        Ok(_) => Err("HOLD: prior live attempt must be reconciled before any retry".into()),
    }
}

pub(super) fn write_once(path: &Path, value: &Value) -> Result<()> {
    let mut file = OpenOptions::new().create_new(true).write(true).open(path)?;
    file.write_all(&serde_json::to_vec(value)?)?;
    file.sync_all()?;
    // Directory fsync is available on Unix. Windows uses the flushed
    // file handle; power-loss durability is not claimed on either OS.
    #[cfg(unix)]
    fs::File::open(path.parent().ok_or("missing journal parent")?)?.sync_all()?;
    Ok(())
}

pub(super) fn record(
    root: &Path,
    key: ChapterIdentity,
    job: &DatabaseChapterJob,
    model: &str,
    review: Option<&str>,
) -> Result<()> {
    write_once(
        &path(root, key),
        &json!({
            "status":"HOLD_BEFORE_PROVIDER","model":model,
            "account":key.account,"project":key.project,"source":key.source,"chapter":key.chapter,
            "source_hash":job.source_hash(),"xhtml_sha256":job.xhtml_hash(),
            "database_revision":job.revision_binding(),"batch_review":review,
            "workspace":job.workspace().file_name().and_then(|name|name.to_str())
        }),
    )
}

pub(super) fn outcome(workspace: &Path, receipt: &Value) -> Result<()> {
    // No provider body, secret, prompt or raw transport error in this file.
    write_once(
        &workspace.join("live_outcome.json"),
        &json!({
            "status":receipt["status"],"revision_id":receipt["revision_id"],
            "quality_status":receipt["quality_status"],"relative_path":receipt["relative_path"]
        }),
    )
}

pub(super) fn glossary_receipt(workspace: &Path, receipt: &Value) -> Result<()> {
    write_once(&workspace.join("glossary_review.json"), receipt)
}

/// Missing evidence is distinct from malformed or redirected evidence.
pub(super) fn read_optional(file: &Path) -> Result<Option<Value>> {
    read_bounded(file, 65536)
}

pub(super) fn read_bounded(file: &Path, max: u64) -> Result<Option<Value>> {
    let meta = match fs::symlink_metadata(file) {
        Ok(meta) => meta,
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        Err(error) => return Err(error.into()),
    };
    if !meta.is_file() || meta.file_type().is_symlink() || file.canonicalize()? != file {
        return Err("invalid live recovery evidence path".into());
    }
    if meta.len() > max {
        return Err("oversized live recovery evidence".into());
    }
    let bytes = fs::read(file)?;
    if bytes.len() as u64 > max {
        return Err("oversized live recovery evidence".into());
    }
    Ok(Some(serde_json::from_slice(&bytes)?))
}

pub(super) fn read_intent(root: &Path, key: ChapterIdentity) -> Result<Option<Value>> {
    read_optional(&path(root, key))
}
