//! Stage an authenticated ZIP into a new directory only. No overwrite,
//! extraction into the running application, process launch, or data migration.
use super::manifest::{safe_path, FileSpec, Version};
use super::trust::VerifiedPackage;
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, BTreeSet};
use std::fs::{self, File, OpenOptions};
use std::io::{Cursor, Read, Write};
use std::path::{Path, PathBuf};

type Result<T> = std::result::Result<T, String>;

#[derive(Debug)]
pub struct StagedUpdate {
    directory: PathBuf,
    version: Version,
}

impl StagedUpdate {
    pub fn directory(&self) -> &Path {
        &self.directory
    }

    pub fn version(&self) -> Version {
        self.version
    }
}

fn io(error: std::io::Error) -> String {
    error.to_string()
}

fn directory(path: &Path) -> Result<()> {
    let meta = fs::symlink_metadata(path).map_err(io)?;
    if !meta.file_type().is_dir() || reparse(&meta) {
        return Err("staging parent must be an ordinary directory".into());
    }
    Ok(())
}

#[cfg(windows)]
fn reparse(meta: &fs::Metadata) -> bool {
    use std::os::windows::fs::MetadataExt;
    meta.file_attributes() & 0x400 != 0
}

#[cfg(not(windows))]
fn reparse(meta: &fs::Metadata) -> bool {
    meta.file_type().is_symlink()
}

fn copy_exact(reader: &mut impl Read, file: &mut File, spec: &FileSpec) -> Result<()> {
    let mut hash = Sha256::new();
    let mut total = 0u64;
    let mut block = [0u8; 65536];
    loop {
        let count = reader.read(&mut block).map_err(io)?;
        if count == 0 {
            break;
        }
        total = total
            .checked_add(count as u64)
            .ok_or("file size overflow")?;
        if total > spec.size {
            return Err("ZIP entry exceeds signed expanded size".into());
        }
        file.write_all(&block[..count]).map_err(io)?;
        hash.update(&block[..count]);
    }
    if total != spec.size || format!("{:x}", hash.finalize()) != spec.sha256 {
        return Err("ZIP entry differs from signed file size or SHA-256".into());
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let mode = if spec.executable { 0o755 } else { 0o644 };
        file.set_permissions(fs::Permissions::from_mode(mode))
            .map_err(io)?;
    }
    file.sync_all().map_err(io)
}

fn extract(package: &VerifiedPackage, destination: &Path) -> Result<()> {
    let mut archive =
        zip::ZipArchive::new(Cursor::new(package.bytes())).map_err(|err| err.to_string())?;
    let files: BTreeMap<_, _> = package
        .offer()
        .artifact()
        .files
        .iter()
        .map(|file| (file.path.as_str(), file))
        .collect();
    if archive.len() != files.len() {
        return Err("ZIP entry count differs from signed file list".into());
    }
    let mut seen = BTreeSet::new();
    for index in 0..archive.len() {
        let mut entry = archive.by_index(index).map_err(|err| err.to_string())?;
        let name = entry.name().to_owned();
        if !safe_path(&name)
            || !entry.is_file()
            || entry
                .unix_mode()
                .is_some_and(|mode| mode & 0o170000 != 0 && mode & 0o170000 != 0o100000)
            || !seen.insert(name.clone())
        {
            return Err("unsafe or duplicate ZIP entry".into());
        }
        let spec = files.get(name.as_str()).ok_or("unsigned ZIP entry")?;
        if entry.size() != spec.size {
            return Err("ZIP entry size differs from signed file list".into());
        }
        let path = destination.join(&name);
        fs::create_dir_all(path.parent().ok_or("missing file parent")?).map_err(io)?;
        let mut file = OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&path)
            .map_err(io)?;
        copy_exact(&mut entry, &mut file, spec)?;
    }
    Ok(())
}

/// The caller must own a private, quiescent staging parent. The candidate is
/// written to a new child; no existing directory is ever overwritten. On
/// error retain the incomplete stage for diagnosis, never delete arbitrary
/// files. No install or activation authority is granted by this type.
pub fn stage(package: &VerifiedPackage, parent: &Path) -> Result<StagedUpdate> {
    directory(parent)?;
    let parent = parent.canonicalize().map_err(io)?;
    let version = package.offer().version();
    let destination = parent.join(format!("fuul-stage-{version}"));
    fs::create_dir(&destination).map_err(io)?;
    extract(package, &destination)?;
    super::tree::verify_signed(&destination, &package.offer().artifact().files)?;
    Ok(StagedUpdate {
        directory: destination,
        version,
    })
}
