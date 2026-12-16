//! Durable local monitor intent, separate from both WAL databases.
use crate::{settings_io, Result};
use serde::{de::DeserializeOwned, Serialize};
use std::{fs, io::Read, path::Path};

const NAME: &str = ".fuul-source-monitor-pending.json";
const MAX_BYTES: u64 = 16 * 1024 * 1024;

pub(crate) fn pending(root: &Path) -> Result<bool> {
    match fs::symlink_metadata(root.join(NAME)) {
        Ok(meta) if meta.is_file() && !meta.file_type().is_symlink() => Ok(true),
        Ok(_) => Err("invalid source monitor recovery path".into()),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(false),
        Err(error) => Err(error.into()),
    }
}

pub(crate) fn require_clear(root: &Path) -> Result<()> {
    if pending(root)? {
        return Err("source monitor recovery required before backup or restore".into());
    }
    Ok(())
}

fn sync_directory(root: &Path) -> Result<()> {
    #[cfg(unix)]
    fs::File::open(root)?.sync_all()?;
    #[cfg(not(unix))]
    let _ = root;
    Ok(())
}

pub(crate) fn write<T: Serialize>(root: &Path, value: &T) -> Result<()> {
    require_clear(root)?;
    let bytes = serde_json::to_vec(value)?;
    if bytes.is_empty() || bytes.len() as u64 > MAX_BYTES {
        return Err("monitor journal exceeds budget".into());
    }
    settings_io::write_bytes(&root.join(NAME), &bytes)?;
    sync_directory(root)
}

pub(crate) fn read<T: DeserializeOwned>(root: &Path) -> Result<Option<T>> {
    if !pending(root)? {
        return Ok(None);
    }
    let path = root.join(NAME);
    if path.canonicalize()? != path {
        return Err("redirected monitor journal".into());
    }
    let mut bytes = Vec::new();
    fs::File::open(path)?
        .take(MAX_BYTES + 1)
        .read_to_end(&mut bytes)?;
    if bytes.is_empty() || bytes.len() as u64 > MAX_BYTES {
        return Err("invalid monitor journal size".into());
    }
    Ok(Some(serde_json::from_slice(&bytes)?))
}

pub(crate) fn finish(root: &Path) -> Result<()> {
    fs::remove_file(root.join(NAME))?;
    sync_directory(root)
}
