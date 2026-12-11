//! Stage everything together, reserve names for cooperating exporters.
use super::super::txt_model::TxtExportOptions;
use super::part::safe_filename;
use crate::Result;
use std::{
    fs::{self, File, OpenOptions},
    io::ErrorKind,
    path::{Path, PathBuf},
    sync::atomic::{AtomicU64, Ordering},
};

static SERIAL: AtomicU64 = AtomicU64::new(0);

struct Reservation {
    path: PathBuf,
    file: Option<File>,
}

impl Drop for Reservation {
    fn drop(&mut self) {
        drop(self.file.take());
        let _ = fs::remove_file(&self.path);
    }
}

pub(super) struct Stage {
    path: PathBuf,
    final_path: PathBuf,
    reservation: Reservation,
    committed: bool,
}

fn stem(options: &TxtExportOptions<'_>) -> Result<String> {
    let time = options.timestamp.as_bytes();
    if time.len() != 15
        || time[8] != b'_'
        || time
            .iter()
            .enumerate()
            .any(|(i, b)| i != 8 && !b.is_ascii_digit())
    {
        return Err("invalid Boosty export timestamp".into());
    }
    let suffix = if options.rulate_book_id > 0 {
        format!("_R{}", options.rulate_book_id)
    } else {
        String::new()
    };
    Ok(safe_filename(
        &format!(
            "Boosty_TXT_{}{suffix}_{}",
            safe_filename(options.book_title, 40),
            options.timestamp
        ),
        105,
    ))
}

fn missing(path: &Path) -> Result<bool> {
    match fs::symlink_metadata(path) {
        Ok(_) => Ok(false),
        Err(e) if e.kind() == ErrorKind::NotFound => Ok(true),
        Err(e) => Err(e.into()),
    }
}

fn reserve(root: &Path, stem: &str) -> Result<(PathBuf, Reservation)> {
    for serial in 1..=10_000 {
        let name = if serial == 1 {
            stem.to_owned()
        } else {
            format!("{stem}_{serial}")
        };
        let target = root.join(&name);
        let lock = root.join(format!(".{name}.fuul-lock"));
        let file = match OpenOptions::new().write(true).create_new(true).open(&lock) {
            Ok(file) => file,
            Err(e) if e.kind() == ErrorKind::AlreadyExists => continue,
            Err(e) => return Err(e.into()),
        };
        let reservation = Reservation {
            path: lock,
            file: Some(file),
        };
        if missing(&target)? {
            return Ok((target, reservation));
        }
    }
    Err("too many Boosty export directory collisions".into())
}

fn staging(root: &Path) -> Result<PathBuf> {
    for _ in 0..10_000 {
        let serial = SERIAL.fetch_add(1, Ordering::Relaxed);
        let path = root.join(format!("._boosty_txt_{}_{serial}", std::process::id()));
        match fs::create_dir(&path) {
            Ok(()) => return Ok(path),
            Err(e) if e.kind() == ErrorKind::AlreadyExists => continue,
            Err(e) => return Err(e.into()),
        }
    }
    Err("unable to create Boosty TXT staging directory".into())
}

impl Stage {
    pub(super) fn new(root: &Path, options: &TxtExportOptions<'_>) -> Result<Self> {
        let stem = stem(options)?;
        fs::create_dir_all(root)?;
        let (final_path, reservation) = reserve(root, &stem)?;
        let path = staging(root)?;
        Ok(Self {
            path,
            final_path,
            reservation,
            committed: false,
        })
    }

    pub(super) fn path(&self) -> &Path {
        &self.path
    }

    pub(super) fn commit(mut self) -> Result<PathBuf> {
        // The reservation excludes other FUUL exporters. Never knowingly
        // replace an existing destination, including a symlink.
        if !missing(&self.final_path)? || !self.reservation.path.is_file() {
            return Err("Boosty export destination changed".into());
        }
        fs::rename(&self.path, &self.final_path)?;
        self.committed = true;
        Ok(self.final_path.clone())
    }
}

impl Drop for Stage {
    fn drop(&mut self) {
        if !self.committed {
            let _ = fs::remove_dir_all(&self.path);
        }
    }
}
