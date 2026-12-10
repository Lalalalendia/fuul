//! Session-bound recovery snapshot and service continuation.
use crate::types::{Error, Result};
use fuul_storage_core::{
    quality_store::QualityStore,
    queue::{epub_signature, Queue},
};
use std::{
    fs,
    path::PathBuf,
    sync::Arc,
    time::{Duration, SystemTime, UNIX_EPOCH},
};

pub struct RuntimeConfig {
    pub session_id: String,
    pub project: PathBuf,
    pub epub: PathBuf,
    pub snapshot: PathBuf,
    pub max_workers: usize,
    pub ramp_up: Duration,
    pub monitor: Duration,
    pub snapshot_interval: Duration,
    pub continue_repairs: bool,
}

impl RuntimeConfig {
    pub(super) fn validate(&self) -> Result<()> {
        let identity = &self.session_id;
        if identity.is_empty()
            || identity.len() > 128
            || !identity
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_'))
        {
            return Err(Error::InvalidConfiguration);
        }
        let bounded = [self.ramp_up, self.monitor, self.snapshot_interval]
            .iter()
            .all(|d| *d <= Duration::from_secs(3600));
        if !bounded
            || self.monitor.is_zero()
            || self.snapshot_interval.is_zero()
            || !self.project.is_dir()
            || !self.epub.is_file()
        {
            return Err(Error::InvalidConfiguration);
        }
        Ok(())
    }
}

pub(super) fn wall_time() -> Result<f64> {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|t| t.as_secs_f64())
        .map_err(|_| Error::Storage)
}

pub(super) struct Target {
    pub config: RuntimeConfig,
    signature: String,
}

fn path_exists(path: &std::path::Path) -> Result<bool> {
    match fs::symlink_metadata(path) {
        Ok(meta) if meta.is_file() && !meta.file_type().is_symlink() => Ok(true),
        Ok(_) => Err(Error::InvalidConfiguration),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(false),
        Err(_) => Err(Error::Storage),
    }
}

impl Target {
    pub fn new(config: RuntimeConfig, resume: bool) -> Result<Self> {
        config.validate()?;
        if path_exists(&config.snapshot)? != resume {
            return Err(Error::InvalidConfiguration);
        }
        let source = config.epub.canonicalize().map_err(|_| Error::Storage)?;
        if config.snapshot == config.epub
            || config.snapshot.canonicalize().ok().as_ref() == Some(&source)
        {
            return Err(Error::InvalidConfiguration);
        }
        let signature = epub_signature(&config.epub).map_err(|_| Error::Storage)?;
        Ok(Self { config, signature })
    }

    pub fn restore(&self) -> Result<Queue> {
        Queue::restore_snapshot(&self.config.snapshot, &self.signature, wall_time()?)
            .map_err(|_| Error::Storage)
    }

    /// Recheck the original identity; never rebind paid work to another book.
    pub async fn save(&self, queue: Arc<Queue>) -> Result<u64> {
        let epub = self.config.epub.clone();
        let snapshot = self.config.snapshot.clone();
        let signature = self.signature.clone();
        tokio::task::spawn_blocking(move || {
            if epub_signature(&epub).map_err(|_| Error::Storage)? != signature {
                return Err(Error::InvalidConfiguration);
            }
            // Conservative watermark: concurrent changes may trigger one
            // extra save, but cannot suppress a newer required snapshot.
            let before = queue.revision();
            queue
                .save_snapshot(
                    &snapshot,
                    epub.to_str().ok_or(Error::InvalidConfiguration)?,
                    &signature,
                )
                .map_err(|_| Error::Storage)?;
            Ok(before)
        })
        .await
        .map_err(|_| Error::Storage)?
    }

    pub fn schedule(&self, queue: &Queue) -> Result<usize> {
        if !self.config.continue_repairs {
            return Ok(0);
        }
        let store = QualityStore::open(&self.config.project).map_err(|_| Error::Storage)?;
        queue
            .schedule_pending_repairs(&store, &self.config.session_id)
            .map_err(|_| Error::Storage)
    }

    pub fn pending_repairs(&self) -> Result<usize> {
        if !self.config.continue_repairs {
            return Ok(0);
        }
        let store = QualityStore::open(&self.config.project).map_err(|_| Error::Storage)?;
        Ok(store
            .pending_repair_ids()
            .map_err(|_| Error::Storage)?
            .len())
    }
}
