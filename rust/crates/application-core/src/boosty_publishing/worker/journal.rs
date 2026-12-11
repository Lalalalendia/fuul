//! Per-run append-only diagnostics: typed metadata, never arbitrary browser errors.
mod payload;

use super::model::{BoostyOperation, BoostyWorkerEvent, BoostyWorkerOutcome};
use chrono::{DateTime, Utc};
use serde_json::Value;
use std::{
    fs::{self, File, OpenOptions},
    io::{self, Write},
    path::{Path, PathBuf},
    sync::atomic::{AtomicU64, Ordering},
    time::SystemTime,
};

static SERIAL: AtomicU64 = AtomicU64::new(0);

pub(super) struct Journal {
    path: PathBuf,
    file: File,
}

fn now() -> DateTime<Utc> {
    SystemTime::now().into()
}

fn create(root: &Path) -> io::Result<Journal> {
    fs::create_dir_all(root)?;
    let timestamp = now().format("%Y%m%dT%H%M%S");
    for _ in 0..10_000 {
        let number = SERIAL.fetch_add(1, Ordering::Relaxed);
        let path = root.join(format!(
            "boosty_{timestamp}_{}_{number}.jsonl",
            std::process::id()
        ));
        let mut options = OpenOptions::new();
        options.write(true).create_new(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            options.mode(0o600);
        }
        match options.open(&path) {
            Ok(file) => return Ok(Journal { path, file }),
            Err(e) if e.kind() == io::ErrorKind::AlreadyExists => continue,
            Err(e) => return Err(e),
        }
    }
    Err(io::Error::other("Boosty journal name exhausted"))
}

impl Journal {
    pub(super) fn start(db: &Path, operation: &BoostyOperation) -> Result<Self, String> {
        let path = db
            .canonicalize()
            .map_err(|_| "Boosty database path unavailable")?;
        let root = path
            .parent()
            .ok_or("missing Boosty data directory")?
            .join("logs")
            .join("boosty");
        let mut journal = create(&root).map_err(|_| "cannot create Boosty diagnostic journal")?;
        journal
            .append(payload::start(operation))
            .and_then(|_| journal.file.sync_all())
            .map_err(|_| "cannot initialize Boosty diagnostic journal")?;
        Ok(journal)
    }

    pub(super) fn path(&self) -> &Path {
        &self.path
    }

    fn append(&mut self, mut value: Value) -> io::Result<()> {
        value["time"] = Value::String(now().to_rfc3339_opts(chrono::SecondsFormat::Millis, true));
        serde_json::to_writer(&mut self.file, &value).map_err(io::Error::other)?;
        self.file.write_all(b"\n")?;
        self.file.flush()
    }

    pub(super) fn progress(&mut self, event: &BoostyWorkerEvent) -> io::Result<()> {
        if let Some(row) = payload::progress(event) {
            self.append(row)?;
        }
        Ok(())
    }

    pub(super) fn finish(
        &mut self,
        outcome: &Result<BoostyWorkerOutcome, String>,
    ) -> io::Result<()> {
        self.append(payload::finish(outcome))?;
        self.file.sync_all()
    }
}

#[cfg(test)]
mod tests;
