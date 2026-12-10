//! Reuse marked Python profiles; never erase unmarked browser data.
use chrono::{DateTime, Utc};
use serde_json::{json, Value};
use std::{
    fs::{self, OpenOptions},
    io::Write,
    path::Path,
};

type Result<T> = std::result::Result<T, String>;

fn timestamp() -> String {
    DateTime::<Utc>::from(std::time::SystemTime::now())
        .to_rfc3339_opts(chrono::SecondsFormat::Secs, true)
}

pub(super) fn verify(path: &Path, account: i64) -> Result<()> {
    let marker = path.join(".my_project_profile.json");
    match fs::symlink_metadata(&marker) {
        Ok(meta) if meta.is_file() && !meta.file_type().is_symlink() => {
            let value: Value = serde_json::from_slice(
                &fs::read(&marker).map_err(|_| "profile marker unreadable")?,
            )
            .map_err(|_| "invalid profile marker")?;
            if value["schema"] != 1 || value["account_id"] != account {
                return Err("profile belongs to another account or schema".into());
            }
            return Ok(());
        }
        Ok(_) => return Err("invalid profile marker file".into()),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
        Err(_) => return Err("profile marker unavailable".into()),
    }
    for entry in fs::read_dir(path).map_err(|_| "profile unreadable")? {
        if entry.map_err(|_| "profile entry unavailable")?.file_name() != ".lock" {
            return Err("nonempty unmarked profile requires explicit migration".into());
        }
    }
    let mut file = OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(marker)
        .map_err(|_| "cannot create profile marker")?;
    let payload = json!({"schema":1,"account_id":account,"created_at":timestamp()});
    writeln!(file, "{payload}")
        .and_then(|_| file.sync_all())
        .map_err(|_| "cannot persist profile marker".into())
}
