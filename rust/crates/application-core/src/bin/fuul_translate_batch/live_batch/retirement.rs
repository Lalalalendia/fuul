//! Close only a verified local prefix with no outstanding provider attempts.
use super::manifest::Manifest;
use crate::journal::Journal;
use fuul_storage_core::{project_store::fixture_write::FixtureWriteSession, Result};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    fs::{self, OpenOptions},
    io::Write,
    path::Path,
    time::SystemTime,
};

fn exists(path: &Path) -> Result<bool> {
    match fs::symlink_metadata(path) {
        Ok(_) => Ok(true),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(false),
        Err(error) => Err(error.into()),
    }
}

fn verify_prefix(root: &Path, scope: [i64; 3], digest: &str, chapters: &[Value]) -> Result<usize> {
    let count = if exists(&root.join(format!(".fuul-batch-{digest}")))? {
        Journal::new(root, scope, digest).resume(chapters)?.len()
    } else {
        0
    };
    let [account, project, source] = scope;
    for chapter in chapters.iter().skip(count) {
        let index = chapter["chapter_index"].as_i64().ok_or("invalid chapter")?;
        let fence = root.join(format!(
            ".fuul-live-{account}-{project}-{source}-{index}.json"
        ));
        if exists(&fence)? {
            return Err("HOLD: retained or uncertain provider attempt must be reconciled".into());
        }
    }
    Ok(count)
}

fn exact_bytes(path: &Path, digest: &str) -> Result<Vec<u8>> {
    let meta = fs::symlink_metadata(path)?;
    if !meta.is_file()
        || meta.file_type().is_symlink()
        || meta.len() > 1024 * 1024
        || path.canonicalize()? != path
    {
        return Err("invalid batch archive path".into());
    }
    let bytes = fs::read(path)?;
    if bytes.len() > 1024 * 1024 || format!("{:x}", Sha256::digest(&bytes)) != digest {
        return Err("batch manifest or archive differs".into());
    }
    Ok(bytes)
}

fn archive(root: &Path, digest: &str) -> Result<()> {
    let active = root.join(".fuul-translation-live-batch.json");
    let target = root.join(format!(".fuul-closed-batch-{digest}.json"));
    let bytes = exact_bytes(&active, digest)?;
    if !exists(&target)? {
        let mut file = OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&target)?;
        file.write_all(&bytes)?;
        file.sync_all()?;
    }
    if exact_bytes(&target, digest)? != bytes || exact_bytes(&active, digest)? != bytes {
        return Err("batch archive readback differs".into());
    }
    #[cfg(unix)]
    fs::File::open(root)?.sync_all()?;
    fs::remove_file(active)?;
    #[cfg(unix)]
    fs::File::open(root)?.sync_all()?;
    Ok(())
}

pub(crate) fn retire(root: &Path, scope: [i64; 3], digest: &str) -> Result<Value> {
    let timestamp = chrono::DateTime::<chrono::Utc>::from(SystemTime::now()).to_rfc3339();
    let _writer = FixtureWriteSession::open(root, &timestamp)?;
    let manifest = Manifest::load(root, scope, digest)?;
    let chapters: Vec<Value> = serde_json::from_value(serde_json::to_value(&manifest.chapters)?)?;
    let saved = verify_prefix(root, scope, digest, &chapters)?;
    archive(root, digest)?;
    Ok(json!({
        "event":"finished","job_kind":"translation_batch","status":"BATCH_RETIRED",
        "done":saved,"total":chapters.len(),"unstarted":chapters.len()-saved,
        "archived_sha256":digest,"provider_starts":0,"worker_closed":true,"production_authority":false
    }))
}
