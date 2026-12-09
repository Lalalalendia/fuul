//! Serialize read/modify/replace using the Python settings.json.lock path.
//! Never truncate the target before the replacement is complete.
use serde_json::Value;
use std::{
    ffi::OsString,
    fs::{self, File, OpenOptions},
    io::{self, Write},
    path::{Path, PathBuf},
    sync::atomic::{AtomicU64, Ordering},
    thread,
    time::Duration,
};

static NEXT_TEMP: AtomicU64 = AtomicU64::new(0);

pub(crate) fn invalid() -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, "invalid settings structure")
}

pub(crate) fn lock(path: &Path) -> io::Result<File> {
    let mut name = OsString::from(path.as_os_str());
    name.push(".lock");
    let file = OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .open(name)?;
    // Python on Windows locks byte zero; initialize the same lock file.
    if file.metadata()?.len() == 0 {
        file.set_len(1)?;
    }
    file.lock()?;
    Ok(file)
}

pub(crate) fn read(path: &Path) -> io::Result<Value> {
    let bytes = fs::read(path)?;
    let value: Value = serde_json::from_slice(&bytes).map_err(|_| invalid())?;
    if !value.is_object() {
        return Err(invalid());
    }
    Ok(value)
}

pub(crate) struct Temp(pub(crate) PathBuf);

impl Drop for Temp {
    fn drop(&mut self) {
        let _ = fs::remove_file(&self.0);
    }
}

pub(crate) fn temp(path: &Path) -> io::Result<(Temp, File)> {
    let mut options = OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    for _ in 0..20 {
        let mut name = OsString::from(path.as_os_str());
        name.push(format!(
            ".{}.{}.tmp",
            std::process::id(),
            NEXT_TEMP.fetch_add(1, Ordering::Relaxed)
        ));
        let target = PathBuf::from(name);
        match options.open(&target) {
            Ok(file) => return Ok((Temp(target), file)),
            Err(error) if error.kind() == io::ErrorKind::AlreadyExists => {}
            Err(error) => return Err(error),
        }
    }
    Err(io::Error::new(
        io::ErrorKind::AlreadyExists,
        "unable to allocate settings temp file",
    ))
}

pub(crate) fn replace(src: &Path, dst: &Path) -> io::Result<()> {
    for attempt in 0..20 {
        match fs::rename(src, dst) {
            Ok(()) => return Ok(()),
            Err(error)
                if cfg!(windows)
                    && matches!(error.raw_os_error(), Some(5 | 32 | 33))
                    && attempt < 19 =>
            {
                thread::sleep(Duration::from_millis(((attempt + 1) * 5).min(50)));
            }
            Err(error) => return Err(error),
        }
    }
    unreachable!("bounded replacement loop")
}

pub(crate) fn write(path: &Path, value: &Value) -> io::Result<()> {
    let bytes = serde_json::to_vec_pretty(value).map_err(|_| invalid())?;
    write_bytes(path, &bytes)
}

pub(crate) fn write_bytes(path: &Path, bytes: &[u8]) -> io::Result<()> {
    let (temp, mut file) = temp(path)?;
    file.write_all(bytes)?;
    file.sync_all()?;
    drop(file);
    replace(&temp.0, path)
}
