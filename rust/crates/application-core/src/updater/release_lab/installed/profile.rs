//! Real read-only SQLite startup and verified backup in a disposable profile.
use super::super::super::manifest::Version;
use super::super::super::tree::{file_fingerprint, io, is_dir, ordinary, Result};
use fuul_storage_core::{archive, snapshot};
use std::fs::{self, File, OpenOptions};
use std::io::Read;
use std::path::{Path, PathBuf};

pub(super) struct Profile {
    root: PathBuf,
    database: PathBuf,
    initial_hash: String,
    _lease: File,
}

fn no_sidecars(database: &Path) -> Result<()> {
    for suffix in ["-wal", "-shm", "-journal"] {
        let mut path = database.as_os_str().to_os_string();
        path.push(suffix);
        if ordinary(Path::new(&path))?.is_some() {
            return Err("profile has an unclosed SQLite sidecar; HOLD".into());
        }
    }
    Ok(())
}

impl Profile {
    pub(super) fn open(root: &Path) -> Result<Self> {
        let root = root.join("fuul-native-profile");
        if !is_dir(&root)? {
            return Err("disposable profile absent".into());
        }
        let marker = root.join(".fuul-test-profile");
        if !ordinary(&marker)?.is_some_and(|meta| meta.is_file() && meta.len() == 11) {
            return Err("fixture profile marker absent".into());
        }
        let mut lease = OpenOptions::new()
            .read(true)
            .write(true)
            .open(marker)
            .map_err(io)?;
        lease.try_lock().map_err(|error| error.to_string())?;
        let mut marker_bytes = Vec::new();
        (&mut lease)
            .take(32)
            .read_to_end(&mut marker_bytes)
            .map_err(io)?;
        if marker_bytes != b"disposable\n" {
            return Err("invalid locked disposable profile marker".into());
        }
        let database = root.join("projects.sqlite3");
        let initial_hash = file_fingerprint(&database)?;
        no_sidecars(&database)?;
        let discovered = snapshot::discover_databases(&root).map_err(|error| error.to_string())?;
        if discovered.len() != 1
            || discovered[0].0 != "projects.sqlite3"
            || discovered[0].1 != database
        {
            return Err("lab accepts only the closed disposable projects database".into());
        }
        Ok(Self {
            root,
            database,
            initial_hash,
            _lease: lease,
        })
    }

    pub(super) fn database(&self) -> &Path {
        &self.database
    }

    pub(super) fn unchanged(&self) -> Result<()> {
        no_sidecars(&self.database)?;
        if file_fingerprint(&self.database)? != self.initial_hash {
            return Err("profile bytes changed; preserve evidence and HOLD".into());
        }
        Ok(())
    }

    pub(super) fn backup(&self, install_root: &Path, version: Version) -> Result<()> {
        self.unchanged()?;
        let backups = self.root.join("db_backups");
        if !is_dir(&backups)? {
            fs::create_dir(&backups).map_err(io)?;
        }
        if ordinary(&self.root.join(".fuul_restore_txn"))?.is_some()
            || ordinary(&backups.join("restore_pending.json"))?.is_some()
        {
            return Err("pending profile recovery; update HOLD".into());
        }
        let target = backups.join(format!("db_m10_{version}.zip"));
        let stage = install_root.join(format!(".backup-stage-{version}"));
        let time = chrono::DateTime::<chrono::Utc>::from(std::time::SystemTime::now()).to_rfc3339();
        let report = archive::create_backup(&self.root, &stage, &target, "startup", &time, &time)
            .map_err(|error| error.to_string())?;
        if report["manifest"]["database_count"].as_u64() != Some(1)
            || !report["cleanup_warning"].is_null()
            || archive::verify_archive(&target).map_err(|error| error.to_string())?
                != report["manifest"]
        {
            return Err("verified pre-update profile snapshot required".into());
        }
        self.unchanged()
    }
}
