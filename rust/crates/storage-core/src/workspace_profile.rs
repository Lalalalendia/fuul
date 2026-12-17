//! Explicit admission for an existing user-owned profile; no test marker is
//! fabricated. Native owner and writer locks are distinct. The frozen Python
//! application is not a participant in these locks and must be closed.
use crate::Result;
use std::{
    fs::{self, File, Metadata, OpenOptions},
    io::Write,
    path::Path,
};

const LIVE: &str = ".fuul-live-profile";
const LIVE_BYTES: &[u8] = b"FUUL live profile v1\n";
const INCOMPATIBLE: &[&str] = &[
    ".fuul-test-profile",
    ".fuul-managed-profile",
    ".fuul-workspace-ready",
    ".fuul-publication-lab",
];

#[cfg(windows)]
fn linked(meta: &Metadata) -> bool {
    use std::os::windows::fs::MetadataExt;
    meta.file_attributes() & 0x400 != 0
}

#[cfg(not(windows))]
fn linked(meta: &Metadata) -> bool {
    meta.file_type().is_symlink()
}

fn optional(path: &Path) -> Result<Option<Metadata>> {
    match fs::symlink_metadata(path) {
        Ok(meta) if !linked(&meta) => Ok(Some(meta)),
        Ok(_) => Err("redirected profile path".into()),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(None),
        Err(error) => Err(error.into()),
    }
}

fn regular(path: &Path) -> Result<Metadata> {
    let meta = optional(path)?.ok_or("missing profile file")?;
    if !meta.is_file() || path.canonicalize()? != path {
        return Err("ordinary canonical profile file required".into());
    }
    Ok(meta)
}

pub fn check_candidate(root: &Path) -> Result<()> {
    let meta = optional(root)?.ok_or("missing profile directory")?;
    if !root.is_absolute() || !meta.is_dir() || root.canonicalize()? != root {
        return Err("ordinary canonical profile directory required".into());
    }
    for name in INCOMPATIBLE {
        if optional(&root.join(name))?.is_some() {
            return Err("a disposable or recorded laboratory profile is not live user data".into());
        }
    }
    regular(&root.join("projects.sqlite3"))?;
    Ok(())
}

pub fn is_live(root: &Path) -> Result<bool> {
    let marker = root.join(LIVE);
    if optional(&marker)?.is_none() {
        return Ok(false);
    }
    check_candidate(root)?;
    if regular(&marker)?.len() != LIVE_BYTES.len() as u64 || fs::read(marker)? != LIVE_BYTES {
        return Err("invalid live profile admission marker".into());
    }
    Ok(true)
}

fn lock(root: &Path, name: &str) -> Result<File> {
    let path = root.join(name);
    let file = match OpenOptions::new()
        .read(true)
        .write(true)
        .create_new(true)
        .open(&path)
    {
        Ok(file) => file,
        Err(error) if error.kind() == std::io::ErrorKind::AlreadyExists => {
            regular(&path)?;
            OpenOptions::new().read(true).write(true).open(&path)?
        }
        Err(error) => return Err(error.into()),
    };
    file.try_lock()
        .map_err(|error| format!("Profile is already in use: {error}"))?;
    if file.metadata()?.len() != 0 {
        return Err("invalid profile lock file".into());
    }
    Ok(file)
}

pub fn owner_lock(root: &Path) -> Result<File> {
    lock(root, ".fuul-managed-owner.lock")
}

pub fn live_writer_lock(root: &Path) -> Result<File> {
    check_candidate(root)?;
    lock(root, ".fuul-live-writer.lock")
}

/// Caller holds both exclusive native locks and has checked SQLite
/// compatibility and pending recovery. Only this small marker is created.
pub fn admit(root: &Path) -> Result<()> {
    check_candidate(root)?;
    if is_live(root)? {
        return Ok(());
    }
    let marker = root.join(LIVE);
    let mut file = OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(&marker)?;
    let result = file.write_all(LIVE_BYTES).and_then(|_| file.sync_all());
    drop(file);
    if let Err(error) = result {
        let _ = fs::remove_file(marker);
        return Err(error.into());
    }
    Ok(())
}
