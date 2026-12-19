//! Canonical, private ordinary workspace paths.
use fuul_storage_core::{workspace_profile, Result};
use std::{
    fs::{self, Metadata},
    path::{Path, PathBuf},
};

pub(super) const NAME: &str = "fuul-native-workspace";
pub(super) const READY: &str = ".fuul-workspace-ready";
pub(super) const READY_BYTES: &[u8] = b"FUUL local workspace v1\n";

#[cfg(windows)]
fn linked(meta: &Metadata) -> bool {
    use std::os::windows::fs::MetadataExt;
    meta.file_attributes() & 0x400 != 0
}

#[cfg(not(windows))]
fn linked(meta: &Metadata) -> bool {
    meta.file_type().is_symlink()
}

pub(super) fn ordinary(path: &Path) -> Result<Metadata> {
    let meta = fs::symlink_metadata(path)?;
    if linked(&meta) || !(meta.is_dir() || meta.is_file()) {
        return Err("Linked or special profile paths are not supported".into());
    }
    Ok(meta)
}

pub(super) fn directory(path: &Path) -> Result<PathBuf> {
    if !path.is_absolute() || !ordinary(path)?.is_dir() {
        return Err("Select an existing absolute data directory".into());
    }
    Ok(path.canonicalize()?)
}

pub(super) fn private_directory(path: &Path) -> Result<()> {
    let mut builder = fs::DirBuilder::new();
    builder.recursive(false);
    #[cfg(unix)]
    {
        use std::os::unix::fs::DirBuilderExt;
        builder.mode(0o700);
    }
    builder.create(path)?;
    Ok(())
}

fn marker(root: &Path, name: &str, expected: &[u8]) -> Result<()> {
    let path = root.join(name);
    let meta = ordinary(&path)?;
    if !meta.is_file() || meta.len() != expected.len() as u64 || fs::read(path)? != expected {
        return Err("Incomplete or invalid local workspace".into());
    }
    Ok(())
}

pub(super) fn check(requested: &Path) -> Result<()> {
    let root = directory(requested)?;
    if workspace_profile::is_live(&root)? {
        return Ok(());
    }
    if root.file_name().and_then(|n| n.to_str()) != Some(NAME) {
        return Err("Invalid local workspace name".into());
    }
    marker(&root, READY, READY_BYTES)?;
    marker(&root, ".fuul-test-profile", b"disposable\n")?;
    marker(&root, ".fuul-managed-profile", b"managed-disposable\n")?;
    if !ordinary(&root.join("projects.sqlite3"))?.is_file() {
        return Err("Local workspace database missing".into());
    }
    Ok(())
}
