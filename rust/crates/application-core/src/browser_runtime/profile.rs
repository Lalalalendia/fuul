//! Legacy-compatible account directory and exclusive, conservative ownership.
mod marker;

use chrono::{DateTime, Utc};
use serde_json::{json, Value};
use std::{
    collections::HashSet,
    fs::{self, OpenOptions},
    io::Write,
    path::{Path, PathBuf},
    sync::{Mutex, OnceLock},
    time::SystemTime,
};

type Result<T> = std::result::Result<T, String>;

fn active() -> &'static Mutex<HashSet<i64>> {
    static ACTIVE: OnceLock<Mutex<HashSet<i64>>> = OnceLock::new();
    ACTIVE.get_or_init(|| Mutex::new(HashSet::new()))
}

fn login_fragment(login: &str) -> String {
    let login = login.trim();
    let mut result = String::new();
    let mut invalid = false;
    for c in login.chars() {
        if c.is_ascii_alphanumeric() || matches!(c, '.' | '_' | '-') {
            invalid = false;
            result.push(c);
        } else if !invalid {
            invalid = true;
            result.push('_');
        }
    }
    if result.is_empty() {
        "user".into()
    } else {
        result
    }
}

pub fn shared_profile(root: &Path, account: i64, login: &str) -> Result<PathBuf> {
    if account <= 0 {
        return Err("invalid browser account ID".into());
    }
    let suffix = if login.is_empty() {
        String::new()
    } else {
        format!("_{}", login_fragment(login))
    };
    Ok(root.join(format!("acc_{account}{suffix}")))
}

pub(super) fn timestamp() -> String {
    DateTime::<Utc>::from(SystemTime::now()).to_rfc3339_opts(chrono::SecondsFormat::Secs, true)
}

struct Registration(i64);

impl Drop for Registration {
    fn drop(&mut self) {
        if let Ok(mut active) = active().lock() {
            active.remove(&self.0);
        }
    }
}

pub(super) struct Profile {
    pub path: PathBuf,
    _registration: Registration,
    payload: Value,
    retain: bool,
}

impl Profile {
    pub fn acquire(root: &Path, account: i64, login: &str) -> Result<Self> {
        let path = shared_profile(root, account, login)?;
        Self::acquire_path(path, account, true)
    }

    /// Reopen an explicitly bound legacy directory, never invent a new one.
    pub fn acquire_existing(path: &Path, account: i64) -> Result<Self> {
        if account <= 0 || !path.is_absolute() || !path.is_dir() {
            return Err("invalid or missing existing browser profile".into());
        }
        Self::acquire_path(path.to_path_buf(), account, false)
    }

    fn acquire_path(path: PathBuf, account: i64, create: bool) -> Result<Self> {
        if !active()
            .lock()
            .map_err(|_| "browser registry unavailable")?
            .insert(account)
        {
            return Err("account browser already active".into());
        }
        Self::lock(path, Registration(account), create)
    }

    fn lock(path: PathBuf, registration: Registration, create: bool) -> Result<Self> {
        let account = registration.0;
        if create {
            fs::create_dir_all(&path).map_err(|_| "cannot create browser profile")?;
        }
        if fs::symlink_metadata(&path)
            .map_err(|_| "profile missing")?
            .file_type()
            .is_symlink()
        {
            return Err("symlinked browser profile refused".into());
        }
        let path = path.canonicalize().map_err(|_| "invalid browser profile")?;
        let payload = json!({"pid":std::process::id(),"created_at":timestamp(),"profile_dir":path,
            "owner":"fuul-rust","nonce":format!("{:?}",SystemTime::now())});
        let mut file = OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(path.join(".lock"))
            .map_err(|_| "browser profile is locked; reconcile existing owner manually")?;
        if writeln!(file, "{payload}")
            .and_then(|_| file.sync_all())
            .is_err()
        {
            // A partial lock remains rather than risk releasing another owner.
            return Err("cannot persist browser profile lock".into());
        }
        drop(file);
        let profile = Self {
            path,
            _registration: registration,
            payload,
            retain: false,
        };
        marker::verify(&profile.path, account)?;
        // A persistent Chromium process or stale singleton must never be
        // deleted automatically: Chrome itself is the final ownership guard.
        Ok(profile)
    }

    pub fn retain_lock(&mut self) {
        self.retain = true;
    }
}

impl Drop for Profile {
    fn drop(&mut self) {
        let lock = self.path.join(".lock");
        if !self.retain
            && fs::read(&lock)
                .ok()
                .and_then(|b| serde_json::from_slice::<Value>(&b).ok())
                .as_ref()
                == Some(&self.payload)
        {
            let _ = fs::remove_file(lock);
        }
    }
}

/// Explicit first-profile creation. Do not adopt an existing empty or
/// nonempty directory, and never clean up a possibly valuable partial profile.
pub(crate) fn initialize_new_profile(path: &Path, account: i64) -> Result<()> {
    if account <= 0 || !path.is_absolute() {
        return Err("invalid new browser profile identity".into());
    }
    fs::create_dir(path).map_err(|_| "cannot exclusively create new browser profile directory")?;
    let profile = Profile::acquire_existing(path, account)?;
    drop(profile);
    if path.join(".lock").exists() {
        return Err("new browser profile lock release not confirmed".into());
    }
    Ok(())
}

#[cfg(test)]
mod tests;
