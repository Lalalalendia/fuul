//! Exact installed-tree inventory; private, cooperative filesystem model.
use super::manifest::{safe_path, FileSpec, MAX_FILES, MAX_INSTALLED};
use super::trust::digest;
use serde::Serialize;
use sha2::{Digest, Sha256};
use std::fs::{self, File, Metadata};
use std::io::Read;
use std::path::Path;

pub(super) type Result<T> = std::result::Result<T, String>;

pub(super) fn io(error: std::io::Error) -> String {
    error.to_string()
}

#[cfg(windows)]
fn linked(meta: &Metadata) -> bool {
    use std::os::windows::fs::MetadataExt;
    meta.file_attributes() & 0x400 != 0
}

#[cfg(not(windows))]
fn linked(meta: &Metadata) -> bool {
    meta.file_type().is_symlink()
}

pub(super) fn ordinary(path: &Path) -> Result<Option<Metadata>> {
    match fs::symlink_metadata(path) {
        Ok(meta) if !linked(&meta) => Ok(Some(meta)),
        Ok(_) => Err("linked or reparse-point update path".into()),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(None),
        Err(error) => Err(io(error)),
    }
}

pub(super) fn is_dir(path: &Path) -> Result<bool> {
    match ordinary(path)? {
        None => Ok(false),
        Some(meta) if meta.is_dir() => Ok(true),
        Some(_) => Err("expected ordinary update directory".into()),
    }
}

pub(super) fn sync_dir(path: &Path) -> Result<()> {
    #[cfg(unix)]
    File::open(path)
        .and_then(|file| file.sync_all())
        .map_err(io)?;
    #[cfg(not(unix))]
    let _ = path;
    Ok(())
}

#[derive(Serialize)]
struct Record {
    path: String,
    size: u64,
    sha256: String,
    executable: bool,
}

#[derive(Default)]
struct Inventory {
    files: Vec<Record>,
    total: u64,
}

fn file_record(path: &Path, name: String, meta: &Metadata) -> Result<Record> {
    let mut handle = File::open(path).map_err(io)?;
    let mut hash = Sha256::new();
    let mut remaining = meta.len();
    let mut block = [0u8; 65536];
    while remaining > 0 {
        let cap = remaining.min(block.len() as u64) as usize;
        let count = handle.read(&mut block[..cap]).map_err(io)?;
        if count == 0 {
            return Err("installed file truncated while hashing".into());
        }
        hash.update(&block[..count]);
        remaining -= count as u64;
    }
    if handle.read(&mut block[..1]).map_err(io)? != 0 {
        return Err("installed file grew while hashing".into());
    }
    #[cfg(unix)]
    let executable = {
        use std::os::unix::fs::PermissionsExt;
        meta.permissions().mode() & 0o111 != 0
    };
    #[cfg(not(unix))]
    let executable = false;
    Ok(Record {
        path: name,
        size: meta.len(),
        sha256: format!("{:x}", hash.finalize()),
        executable,
    })
}

impl Inventory {
    fn record(&mut self, path: &Path, name: String, meta: &Metadata) -> Result<()> {
        self.total = self
            .total
            .checked_add(meta.len())
            .ok_or("tree size overflow")?;
        if self.total > MAX_INSTALLED || self.files.len() >= MAX_FILES {
            return Err("installed inventory exceeds signed tree limits".into());
        }
        self.files.push(file_record(path, name, meta)?);
        Ok(())
    }

    fn visit(&mut self, directory: &Path, prefix: &str) -> Result<()> {
        let before = self.files.len();
        for entry in fs::read_dir(directory).map_err(io)? {
            let entry = entry.map_err(io)?;
            let name = entry
                .file_name()
                .into_string()
                .map_err(|_| "non-UTF8 installed path")?;
            let relative = format!("{prefix}{name}");
            if !safe_path(&relative) {
                return Err("unsupported installed path".into());
            }
            let path = entry.path();
            let meta = ordinary(&path)?.ok_or("installed entry disappeared")?;
            if meta.is_dir() {
                self.visit(&path, &format!("{relative}/"))?;
            } else if meta.is_file() {
                self.record(&path, relative, &meta)?;
            } else {
                return Err("special installed file".into());
            }
        }
        if self.files.len() == before {
            return Err("empty or unsigned installed directory".into());
        }
        sync_dir(directory)
    }

    fn read(path: &Path) -> Result<Self> {
        if !is_dir(path)? {
            return Err("installed tree absent".into());
        }
        let mut inventory = Self::default();
        inventory.visit(path, "")?;
        inventory.files.sort_by(|a, b| a.path.cmp(&b.path));
        Ok(inventory)
    }

    fn digest(&self) -> Result<String> {
        serde_json::to_vec(&self.files)
            .map(|bytes| digest(&bytes))
            .map_err(|error| error.to_string())
    }
}

pub(super) fn fingerprint(path: &Path) -> Result<String> {
    Inventory::read(path)?.digest()
}

pub(super) fn verify_signed(path: &Path, expected: &[FileSpec]) -> Result<String> {
    let inventory = Inventory::read(path)?;
    if inventory.files.len() != expected.len() {
        return Err("installed inventory count differs from signed manifest".into());
    }
    let mut expected = expected.iter().collect::<Vec<_>>();
    expected.sort_by(|a, b| a.path.cmp(&b.path));
    for (record, spec) in inventory.files.iter().zip(expected) {
        if record.path != spec.path
            || record.size != spec.size
            || record.sha256 != spec.sha256
            || (cfg!(unix) && record.executable != spec.executable)
        {
            return Err("installed tree differs from signed manifest".into());
        }
    }
    inventory.digest()
}


pub(super) fn file_fingerprint(path: &Path) -> Result<String> {
    let meta = ordinary(path)?.ok_or("fingerprinted file absent")?;
    if !meta.is_file() || meta.len() > MAX_INSTALLED {
        return Err("fingerprinted file outside limits".into());
    }
    Ok(file_record(path, String::new(), &meta)?.sha256)
}
