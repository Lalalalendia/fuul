//! Existing ordinary workspace, bounded input and no-clobber export.
use crate::Result;
use std::{
    fs::{self, OpenOptions},
    path::{Path, PathBuf},
    time::{SystemTime, UNIX_EPOCH},
};

fn regular(path: &Path) -> Result<fs::Metadata> {
    let info = fs::symlink_metadata(path)?;
    if !info.is_file() || info.file_type().is_symlink() {
        return Err("ordinary file required".into());
    }
    Ok(info)
}

pub fn check_workspace(root: &Path) -> Result<PathBuf> {
    if !root.is_absolute() || fs::symlink_metadata(root)?.file_type().is_symlink() {
        return Err("ordinary absolute workspace required".into());
    }
    let root = root.canonicalize()?;
    if root.file_name().and_then(|n| n.to_str()) != Some("fuul-native-workspace") {
        return Err("ordinary workspace required".into());
    }
    for (name, bytes) in [
        (
            ".fuul-workspace-ready",
            b"FUUL local workspace v1\n".as_slice(),
        ),
        (".fuul-test-profile", b"disposable\n".as_slice()),
        (".fuul-managed-profile", b"managed-disposable\n".as_slice()),
    ] {
        let path = root.join(name);
        if regular(&path)?.len() != bytes.len() as u64 || fs::read(path)? != bytes {
            return Err("invalid workspace marker".into());
        }
    }
    regular(&root.join("projects.sqlite3"))?;
    Ok(root)
}

fn format(path: &Path) -> Result<bool> {
    match path
        .extension()
        .and_then(|s| s.to_str())
        .map(str::to_ascii_lowercase)
        .as_deref()
    {
        Some("docx") => Ok(true),
        Some("zip") => Ok(false),
        _ => Err("choose ZIP or DOCX".into()),
    }
}

pub(super) fn input_format(path: &Path) -> Result<bool> {
    if !path.is_absolute() {
        return Err("absolute exchange input required".into());
    }
    let size = regular(path)?.len();
    if size == 0 || size > 256 * 1024 * 1024 {
        return Err("empty or oversized exchange file".into());
    }
    format(path)
}

pub(super) fn destination(root: &Path, path: &Path) -> Result<PathBuf> {
    format(path)?;
    if !path.is_absolute() {
        return Err("absolute export path required".into());
    }
    let parent = path
        .parent()
        .ok_or("missing export parent")?
        .canonicalize()?;
    if !parent.is_dir() || parent.starts_with(root) {
        return Err("export outside the ordinary workspace".into());
    }
    let target = parent.join(path.file_name().ok_or("missing export filename")?);
    match fs::symlink_metadata(&target) {
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(target),
        _ => Err("export never overwrites existing files".into()),
    }
}

pub(super) struct Stage {
    pub(super) path: PathBuf,
    pub(super) docx: bool,
    dir: PathBuf,
}

impl Stage {
    pub(super) fn new(target: &Path) -> Result<Self> {
        let docx = format(target)?;
        let parent = target.parent().ok_or("missing export parent")?;
        let nonce = SystemTime::now().duration_since(UNIX_EPOCH)?.as_nanos();
        let dir = parent.join(format!(".fuul-exchange-{}-{nonce}", std::process::id()));
        fs::create_dir(&dir)?;
        let path = dir.join(if docx { "payload.docx" } else { "payload.zip" });
        Ok(Self { path, docx, dir })
    }

    pub(super) fn publish(&self, target: &Path) -> Result<()> {
        OpenOptions::new()
            .read(true)
            .write(true)
            .open(&self.path)?
            .sync_all()?;
        fs::hard_link(&self.path, target)?;
        Ok(())
    }
}

impl Drop for Stage {
    fn drop(&mut self) {
        let _ = fs::remove_file(&self.path);
        let _ = fs::remove_dir(&self.dir);
    }
}
