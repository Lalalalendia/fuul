//! Shared read-only disposable-profile boundary for native key reviews.
use fuul_storage_core::{workspace_profile, Result};
use serde_json::Value;
use std::{
    fs,
    path::{Path, PathBuf},
};

fn ordinary(path: &Path) -> Result<fs::Metadata> {
    let meta = fs::symlink_metadata(path)?;
    if meta.file_type().is_symlink() || path.canonicalize()? != path {
        return Err("redirected review profile path".into());
    }
    Ok(meta)
}

fn read_bytes(path: &Path, max: u64) -> Result<Vec<u8>> {
    let meta = ordinary(path)?;
    if !meta.is_file() || meta.len() > max {
        return Err("invalid or oversized review profile file".into());
    }
    let bytes = fs::read(path)?;
    if bytes.len() as u64 > max {
        return Err("oversized review profile file".into());
    }
    Ok(bytes)
}

pub fn verify_review_root(root: &Path) -> Result<()> {
    if workspace_profile::is_live(root)? {
        return Ok(());
    }
    if !root
        .file_name()
        .and_then(|name| name.to_str())
        .is_some_and(|name| name.starts_with("fuul-native-"))
        || read_bytes(&root.join(".fuul-test-profile"), 32)? != b"disposable\n"
    {
        return Err("disposable review profile required".into());
    }
    ordinary(&root.join("projects.sqlite3"))?;
    Ok(())
}

pub fn profile_files(root: &Path) -> Result<(PathBuf, PathBuf)> {
    let directory = root.join("gemini");
    if !ordinary(&directory)?.is_dir() {
        return Err("missing copied Gemini profile".into());
    }
    let settings = directory.join("settings.json");
    let ledger = directory.join("rpd_ledger.sqlite3");
    for path in [&settings, &ledger] {
        if !ordinary(path)?.is_file() {
            return Err("live pilot requires existing settings and RPD ledger".into());
        }
    }
    for name in [
        "settings.json.lock",
        "rpd_ledger.sqlite3-wal",
        "rpd_ledger.sqlite3-shm",
        "rpd_ledger.sqlite3-journal",
    ] {
        let path = directory.join(name);
        match fs::symlink_metadata(&path) {
            Ok(_) if ordinary(&path)?.is_file() => {}
            Ok(_) => return Err("invalid live pilot sidecar".into()),
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => {}
            Err(error) => return Err(error.into()),
        }
    }
    Ok((settings, ledger))
}

pub(super) fn review_inputs(root: &Path) -> Result<(Value, PathBuf)> {
    let root = root.canonicalize()?;
    verify_review_root(&root)?;
    let (settings, ledger) = profile_files(&root)?;
    let rows = serde_json::from_slice(&read_bytes(&settings, 8 * 1024 * 1024)?)
        .map_err(|_| "invalid copied key settings")?;
    Ok((rows, ledger))
}
