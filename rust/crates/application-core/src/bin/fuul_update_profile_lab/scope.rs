//! Fixed sibling roots and cooperative ownership for a disposable writable twin.
use fuul_application_core::updater::Version;
use fuul_storage_core::Result;
use std::fs::{self, File, Metadata, OpenOptions};
use std::io::Read;
use std::path::{Path, PathBuf};

const INSTALL_MARKER: &[u8] = b"FUUL writable twin install v1\n";
const DATA_MARKER: &[u8] = b"FUUL writable twin data v1\n";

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
        return Err("HOLD: linked or special profile path".into());
    }
    Ok(meta)
}

fn directory(path: &Path) -> Result<PathBuf> {
    if !ordinary(path)?.is_dir() {
        return Err("HOLD: expected ordinary twin directory".into());
    }
    Ok(path.canonicalize()?)
}

fn acquire(root: &Path, marker: &str, expected: &[u8]) -> Result<File> {
    let path = root.join(marker);
    let meta = ordinary(&path)?;
    if !meta.is_file() || meta.len() != expected.len() as u64 {
        return Err("HOLD: invalid writable twin marker".into());
    }
    let mut lease = OpenOptions::new().read(true).write(true).open(path)?;
    lease
        .try_lock()
        .map_err(|error| format!("HOLD: writable twin lease unavailable: {error}"))?;
    let mut bytes = Vec::new();
    (&mut lease).take(128).read_to_end(&mut bytes)?;
    if bytes != expected {
        return Err("HOLD: invalid locked writable twin marker".into());
    }
    Ok(lease)
}

fn managed_leases(data: &Path) -> Result<(File, File)> {
    let owner = acquire(data, ".fuul-managed-profile", b"managed-disposable\n")?;
    let writer = acquire(data, ".fuul-test-profile", b"disposable\n")?;
    Ok((owner, writer))
}

pub struct Scope {
    pub install: PathBuf,
    pub data: PathBuf,
    _install: File,
    _data: File,
    _managed: Option<(File, File)>,
    suffix: String,
}

impl Scope {
    pub fn open(root: &Path, managed: bool) -> Result<Self> {
        if !root.is_absolute() {
            return Err("absolute disposable twin root required".into());
        }
        let root = directory(root)?;
        let install = directory(&root.join("install"))?;
        let data_name = if managed {
            "fuul-native-profile"
        } else {
            "data"
        };
        let data = directory(&root.join(data_name))?;
        if install.parent() != Some(root.as_path())
            || data.parent() != Some(root.as_path())
            || install == data
        {
            return Err("HOLD: install and data must be distinct sibling roots".into());
        }
        let install_lease = acquire(&install, ".fuul-writable-install", INSTALL_MARKER)?;
        let data_lease = acquire(&data, ".fuul-writable-data", DATA_MARKER)?;
        // Match the native GUI lock order: owner before common writer.
        // Both must remain held through the entire offline checkpoint.
        let managed_leases = if managed {
            Some(managed_leases(&data)?)
        } else {
            None
        };
        Ok(Self {
            install,
            data,
            _install: install_lease,
            _data: data_lease,
            _managed: managed_leases,
            suffix: String::new(),
        })
    }

    // The install and data coordinator leases stay held throughout. The
    // existing managed desktop bridge, not the supervisor, owns the GUI's
    // session lease and borrows the common writer for each mutation.
    pub(super) fn desktop_session(&mut self, run: impl FnOnce(&Self) -> Result<()>) -> Result<()> {
        self.validate_backup_paths()?;
        let leases = self._managed.take().ok_or("managed source leases absent")?;
        drop(leases);
        run(self)?;
        // A second process winning either lease makes completion fail closed.
        self._managed = Some(managed_leases(&self.data)?);
        self.validate_backup_paths()
    }

    pub(super) fn select_version(&mut self, version: Version) {
        self.suffix = format!("-{version}");
    }

    pub(super) fn suffix(&self) -> &str {
        &self.suffix
    }

    pub fn validate_backup_paths(&self) -> Result<()> {
        self.validate_paths(false, false)
    }

    pub fn validate_recovery_paths(&self) -> Result<()> {
        self.validate_paths(true, false)
    }

    pub(super) fn validate_release_paths(&self) -> Result<()> {
        self.validate_paths(false, true)
    }

    fn validate_paths(&self, allow_restore_journal: bool, allow_update_fence: bool) -> Result<()> {
        let backups = directory(&self.data.join("db_backups"))?;
        if backups.parent() != Some(self.data.as_path()) {
            return Err("HOLD: redirected backups directory".into());
        }
        let mut pending = vec![
            backups.join("restore_pending.json"),
            self.data.join(".legacy_import_pending.json"),
            self.data.join(".fuul_glossary_txn.json"),
            self.data.join(".fuul-source-monitor-pending.json"),
        ];
        if !allow_update_fence {
            pending.push(self.data.join(".fuul-managed-update-pending"));
        }
        if !allow_restore_journal {
            pending.push(self.data.join(".fuul_restore_txn"));
        }
        for path in pending {
            match fs::symlink_metadata(path) {
                Ok(_) => return Err("HOLD: pending profile recovery".into()),
                Err(error) if error.kind() == std::io::ErrorKind::NotFound => {}
                Err(error) => return Err(error.into()),
            }
        }
        let mut count = 0usize;
        inspect_tree(&self.data, 0, &mut count)
    }
}

// Bound fixture traversal and reject links before the M06 allowlist resolves
// paths. A private cooperative twin is still the precondition.
fn inspect_tree(root: &Path, depth: usize, count: &mut usize) -> Result<()> {
    if depth >= 24 {
        return Err("HOLD: profile nesting exceeds twin limit".into());
    }
    for entry in fs::read_dir(root)? {
        let path = entry?.path();
        *count += 1;
        if *count > 4096 {
            return Err("HOLD: profile exceeds twin entry limit".into());
        }
        if ordinary(&path)?.is_dir() {
            inspect_tree(&path, depth + 1, count)?;
        }
    }
    Ok(())
}
