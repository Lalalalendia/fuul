//! Fixed disposable install layout and OS lock.
use super::super::tree::{fingerprint, io, is_dir, ordinary, sync_dir, Result};
use super::journal::{self, Plan};
use std::fs::{self, File, OpenOptions};
use std::path::{Path, PathBuf};

const MARKER: &[u8] = b"FUUL disposable installation v1\n";

/// Holds the stable OS file lock through stage, retain, activate and recovery.
pub struct FixtureInstall {
    pub(super) root: PathBuf,
    _lock: File,
}

impl FixtureInstall {
    pub fn open(root: &Path) -> Result<Self> {
        if !is_dir(root)? {
            return Err("fixture root absent".into());
        }
        let root = root.canonicalize().map_err(io)?;
        let marker = root.join(".fuul-install-fixture");
        if !ordinary(&marker)?
            .is_some_and(|meta| meta.is_file() && meta.len() == MARKER.len() as u64)
            || fs::read(&marker).map_err(io)? != MARKER
        {
            return Err("HOLD: only disposable FUUL installation fixtures are admitted".into());
        }
        let lock_path = root.join(".fuul-install.lock");
        if ordinary(&lock_path)?.is_some_and(|meta| !meta.is_file()) {
            return Err("invalid installation lock".into());
        }
        let lock = OpenOptions::new()
            .read(true)
            .write(true)
            .create(true)
            .truncate(false)
            .open(&lock_path)
            .map_err(io)?;
        lock.try_lock().map_err(|error| error.to_string())?;
        Ok(Self { root, _lock: lock })
    }

    pub fn current(&self) -> PathBuf {
        self.root.join("current")
    }

    pub(super) fn active(&self) -> PathBuf {
        self.root.join(".fuul-update")
    }

    pub(super) fn previous(&self) -> PathBuf {
        self.active().join("previous")
    }

    pub(super) fn staged(&self, plan: &Plan) -> PathBuf {
        self.active().join(format!("fuul-stage-{}", plan.version))
    }

    pub(super) fn failed(&self) -> PathBuf {
        self.active().join("failed")
    }

    pub(super) fn history(&self, plan: &Plan) -> PathBuf {
        self.root.join(format!(".fuul-history-{}", plan.version))
    }

    pub(super) fn plan(&self) -> Result<Plan> {
        if !is_dir(&self.active())? {
            return Err("active update absent".into());
        }
        journal::read(&self.active())
    }

    pub(super) fn verify_current(&self, plan: &Plan) -> Result<()> {
        if fingerprint(&self.current())? != plan.candidate_hash {
            return Err("current tree differs from admitted candidate".into());
        }
        Ok(())
    }
}

pub(super) fn rename(from: &Path, to: &Path) -> Result<()> {
    if !is_dir(from)? || ordinary(to)?.is_some() {
        return Err("update rename source or destination mismatch".into());
    }
    fs::rename(from, to).map_err(io)?;
    sync_dir(from.parent().ok_or("missing source parent")?)?;
    sync_dir(to.parent().ok_or("missing destination parent")?)
}
