//! Own a whole managed desktop session; borrow a writer only for a mutation.
use fuul_storage_core::project_store::fixture_write::FixtureWriteSession;
use serde_json::Value;
use std::{
    fs::{self, File, OpenOptions},
    io::{self, Read},
    path::Path,
    time::SystemTime,
};

#[derive(Clone, Copy)]
pub enum Mode {
    ReadOnly,
    Persistent,
    Managed,
}

fn open_writer(db: &Path) -> Result<FixtureWriteSession, Box<dyn std::error::Error>> {
    if db.file_name().and_then(|n| n.to_str()) != Some("projects.sqlite3") {
        return Err("fixture writer requires projects.sqlite3".into());
    }
    let timestamp = chrono::DateTime::<chrono::Utc>::from(SystemTime::now()).to_rfc3339();
    FixtureWriteSession::open(db.parent().ok_or("missing profile root")?, &timestamp)
}

struct ManagedOwner {
    // Drop the exclusive session lock before releasing the legacy marker fence.
    _session: File,
    _marker: File,
}

pub struct Authority {
    persistent: Option<FixtureWriteSession>,
    _owner: Option<ManagedOwner>,
}

fn session_lock(root: &Path) -> Result<File, Box<dyn std::error::Error>> {
    let path = root.join(".fuul-managed-owner.lock");
    let file = match OpenOptions::new()
        .read(true)
        .write(true)
        .create_new(true)
        .open(&path)
    {
        Ok(file) => file,
        Err(error) if error.kind() == io::ErrorKind::AlreadyExists => {
            let meta = fs::symlink_metadata(&path)?;
            if !meta.is_file() || meta.file_type().is_symlink() || path.canonicalize()? != path {
                return Err("ordinary managed owner lock required".into());
            }
            OpenOptions::new().read(true).write(true).open(&path)?
        }
        Err(error) => return Err(error.into()),
    };
    file.try_lock()?;
    if file.metadata()?.len() != 0 {
        return Err("invalid managed owner lock".into());
    }
    // Never unlink the lock file: another process may already have it open.
    Ok(file)
}

fn managed_owner(db: &Path) -> Result<ManagedOwner, Box<dyn std::error::Error>> {
    let root = db.parent().ok_or("missing managed profile")?;
    if !root
        .file_name()
        .and_then(|name| name.to_str())
        .is_some_and(|name| name.starts_with("fuul-native-"))
    {
        return Err("managed mode requires a disposable profile".into());
    }
    let marker = root.join(".fuul-managed-profile");
    let meta = fs::symlink_metadata(&marker)?;
    if !meta.is_file() || meta.file_type().is_symlink() || marker.canonicalize()? != marker {
        return Err("ordinary managed profile marker required".into());
    }
    let mut lease = OpenOptions::new().read(true).write(true).open(marker)?;
    // A Windows exclusive file lock also denies readers. Keep the existing
    // updater/older-GUI exclusion protocol with a shared marker fence; a
    // separate exclusive session lock prevents two new GUIs from coexisting.
    lease.try_lock_shared()?;
    let mut bytes = Vec::new();
    (&mut lease).take(32).read_to_end(&mut bytes)?;
    if bytes != b"managed-disposable\n" {
        return Err("invalid managed disposable profile marker".into());
    }
    let session = session_lock(root)?;
    // Ensure an independent writer is not already active, and perform the
    // existing verified startup snapshot/recovery. Release the writer before
    // admitting any child job. Retain the distinct GUI owner lease.
    let writer = open_writer(db)?;
    if !writer.writes_available() {
        return Err("managed profile requires completed startup recovery".into());
    }
    drop(writer);
    Ok(ManagedOwner {
        _session: session,
        _marker: lease,
    })
}

fn mutation(input: &Value) -> bool {
    matches!(
        input["op"].as_str(),
        Some(
            "pin"
                | "source_edit"
                | "translation_edit"
                | "project_lifecycle"
                | "source_monitor_flag"
                | "chapter_link"
                | "chapter_unlink"
                | "glossary_edit"
                | "create_account"
                | "create_project"
                | "file_import"
                | "workspace_keys"
        )
    )
}

impl Authority {
    pub fn open(db: &Path, mode: Mode) -> Result<Self, Box<dyn std::error::Error>> {
        Ok(match mode {
            Mode::ReadOnly => Self {
                persistent: None,
                _owner: None,
            },
            Mode::Persistent => Self {
                persistent: Some(open_writer(db)?),
                _owner: None,
            },
            Mode::Managed => Self {
                persistent: None,
                _owner: Some(managed_owner(db)?),
            },
        })
    }

    pub fn command<T>(
        &mut self,
        db: &Path,
        input: &Value,
        execute: impl FnOnce(Option<&mut FixtureWriteSession>, bool) -> Result<T, String>,
    ) -> Result<T, String> {
        let writable = self._owner.is_some()
            || self
                .persistent
                .as_ref()
                .is_some_and(FixtureWriteSession::writes_available);
        if self._owner.is_some() && mutation(input) {
            let mut writer = open_writer(db).map_err(|_| "managed profile write unavailable")?;
            // Drop this connection and its common marker lease before a
            // successful JSON reply lets the GUI start another worker.
            execute(Some(&mut writer), writable)
        } else {
            execute(self.persistent.as_mut(), writable)
        }
    }
}
