//! Local key management in the ordinary isolated workspace.
//! Reuse Python-compatible JSON locking/replacement and the durable RPD ledger.
use crate::{
    key_settings::{auth_state, migrate_list, valid_gemini_key, KeySettings},
    rpd_ledger::{key_hash, RpdLedger},
    settings_io, workspace_profile, Result,
};
use serde_json::{json, Value};
use std::{
    collections::HashSet,
    fs,
    io::ErrorKind,
    path::{Path, PathBuf},
};

const MAX_SETTINGS: u64 = 8 * 1024 * 1024;

fn ordinary(path: &Path) -> Result<Option<fs::Metadata>> {
    match fs::symlink_metadata(path) {
        Ok(meta) if !meta.file_type().is_symlink() && path.canonicalize()? == path => {
            Ok(Some(meta))
        }
        Ok(_) => Err("redirected Gemini settings path".into()),
        Err(error) if error.kind() == ErrorKind::NotFound => Ok(None),
        Err(error) => Err(error.into()),
    }
}

fn file(path: &Path, limit: u64) -> Result<bool> {
    match ordinary(path)? {
        None => Ok(false),
        Some(meta) if meta.is_file() && meta.len() <= limit => Ok(true),
        Some(_) => Err("invalid Gemini settings file".into()),
    }
}

struct Paths {
    directory: PathBuf,
    settings: PathBuf,
    ledger: PathBuf,
}

impl Paths {
    fn open(root: &Path) -> Result<Self> {
        let marker = root.join(".fuul-workspace-ready");
        if !workspace_profile::is_live(root)?
            && (!file(&marker, 64)? || fs::read(&marker)? != b"FUUL local workspace v1\n")
        {
            return Err("ordinary local workspace required".into());
        }
        let directory = root.join("gemini");
        if ordinary(&directory)?.is_some_and(|meta| !meta.is_dir()) {
            return Err("invalid Gemini directory".into());
        }
        for name in [
            "settings.json.lock",
            "rpd_ledger.sqlite3-wal",
            "rpd_ledger.sqlite3-shm",
            "rpd_ledger.sqlite3-journal",
        ] {
            file(&directory.join(name), u64::MAX)?;
        }
        let settings = directory.join("settings.json");
        let ledger = directory.join("rpd_ledger.sqlite3");
        file(&settings, MAX_SETTINGS)?;
        if !file(&ledger, u64::MAX)? {
            for name in [
                "rpd_ledger.sqlite3-wal",
                "rpd_ledger.sqlite3-shm",
                "rpd_ledger.sqlite3-journal",
            ] {
                if ordinary(&directory.join(name))?.is_some() {
                    return Err("unresolved RPD sidecars without ledger".into());
                }
            }
        }
        Ok(Self {
            directory,
            settings,
            ledger,
        })
    }

    fn read(&self) -> Result<Value> {
        let mut settings = if file(&self.settings, MAX_SETTINGS)? {
            settings_io::read(&self.settings)?
        } else {
            json!({})
        };
        migrate_list(&mut settings)?;
        if settings
            .get("api_keys")
            .is_some_and(|value| value.as_array().is_none_or(|rows| !rows.is_empty()))
        {
            return Err("ambiguous legacy key list; resolve in original settings".into());
        }
        validate_rows(&settings)?;
        Ok(settings)
    }

    fn existing_ledger(&self) -> Result<bool> {
        if !file(&self.ledger, u64::MAX)? {
            return Ok(false);
        }
        // Do not let CREATE IF NOT EXISTS hide a missing historical table.
        let conn = crate::open_read_only(&self.ledger)?;
        conn.prepare(
            "SELECT request_id,key_hash,provider,model_id,started_at FROM request_ledger LIMIT 0",
        )?;
        Ok(true)
    }
}

fn records(settings: &Value) -> Result<&[Value]> {
    settings["api_keys_with_status"]
        .as_array()
        .map(Vec::as_slice)
        .ok_or_else(|| "invalid Gemini key list".into())
}

fn validate_rows(settings: &Value) -> Result<()> {
    let rows = records(settings)?;
    let mut keys = HashSet::new();
    if rows.len() > 128 {
        return Err("too many key records".into());
    }
    for row in rows {
        let key = row["key"].as_str().ok_or("invalid stored key")?;
        if !row.is_object() || key.is_empty() || !keys.insert(key) {
            return Err("invalid or duplicate stored key".into());
        }
    }
    Ok(())
}

fn pending_history(row: &Value) -> bool {
    row.get("requests").is_some()
        || row.get("exhausted_at").is_some()
        || row.get("status_by_model").is_some_and(|models| {
            models.as_object().is_none_or(|models| {
                models.values().any(|status| {
                    !status.is_object()
                        || status.get("requests").is_some_and(|requests| {
                            requests.as_array().is_none_or(|rows| !rows.is_empty())
                        })
                })
            })
        })
}

fn summary(paths: &Paths, settings: &Value) -> Result<Value> {
    let rows: Vec<_> = records(settings)?
        .iter()
        .filter(|row| row["provider"] == "gemini")
        .map(|row| {
            let key = row["key"].as_str().unwrap_or("");
            json!({
                "id":key_hash(key),"auth":auth_state(row),
                "valid_format":valid_gemini_key(key),"history_pending":pending_history(row)
            })
        })
        .collect();
    Ok(json!({
        "keys":rows,"ledger_present":paths.existing_ledger()?,
        "saved":true,"provider_starts":0
    }))
}

fn add(settings: &mut Value, input: &Value) -> Result<()> {
    let key = input["key"].as_str().ok_or("missing key")?.trim();
    if !valid_gemini_key(key) || records(settings)?.len() >= 128 {
        return Err("invalid key format or capacity".into());
    }
    if records(settings)?.iter().any(|row| row["key"] == key) {
        return Err("duplicate key".into());
    }
    settings["api_keys_with_status"]
        .as_array_mut()
        .ok_or("invalid key list")?
        .push(json!({
            "key":key,"provider":"gemini","auth_status":{"state":"unverified"},
            "status_by_model":{}
        }));
    Ok(())
}

fn remove(settings: &mut Value, input: &Value) -> Result<()> {
    let id = input["id"].as_str().ok_or("missing key identifier")?;
    let rows = settings["api_keys_with_status"]
        .as_array_mut()
        .ok_or("invalid key list")?;
    let index = rows
        .iter()
        .position(|row| {
            row["provider"] == "gemini" && key_hash(row["key"].as_str().unwrap_or("")) == id
        })
        .ok_or("unknown Gemini key")?;
    if pending_history(&rows[index]) {
        return Err("legacy history must be preserved before key removal".into());
    }
    rows.remove(index);
    Ok(())
}

fn ensure_ledger(paths: &Paths, settings: &Value, input: &Value) -> Result<()> {
    if paths.existing_ledger()? {
        return Ok(());
    }
    if !records(settings)?.is_empty()
        || input["action"] != "add"
        || input["initialize_empty_ledger"] != true
    {
        return Err("missing existing RPD history; do not reset quota".into());
    }
    // Explicit first-key initialization only, never replace an existing DB.
    drop(RpdLedger::open(&paths.ledger)?);
    Ok(())
}

fn edit(paths: &Paths, input: &Value) -> Result<Value> {
    let action = input["action"].as_str().ok_or("missing key operation")?;
    if !matches!(action, "add" | "remove" | "migrate") {
        return Err("unsupported key operation".into());
    }
    if !paths.directory.exists() && action == "add" {
        fs::create_dir(&paths.directory)?;
    }
    let lock = settings_io::lock(&paths.settings)?;
    let mut settings = paths.read()?;
    // Validate the requested edit before touching the ledger.
    let mut changed = settings.clone();
    match action {
        "add" => add(&mut changed, input)?,
        "remove" => remove(&mut changed, input)?,
        _ => {}
    }
    ensure_ledger(paths, &settings, input)?;
    if action == "migrate" {
        drop(lock);
        let ledger = RpdLedger::open(&paths.ledger)?;
        KeySettings::new(&paths.settings).prepare(&ledger)?;
        drop(ledger);
        settings = paths.read()?;
    } else {
        let bytes = serde_json::to_vec_pretty(&changed)?;
        if bytes.len() as u64 > MAX_SETTINGS {
            return Err("oversized updated settings".into());
        }
        settings_io::write_bytes(&paths.settings, &bytes)?;
        settings = changed;
    }
    summary(paths, &settings)
}

/// The caller holds the common fixture write lease. No provider is created.
pub(crate) fn manage(root: &Path, input: &Value) -> Result<Value> {
    let paths = Paths::open(root)?;
    if input["action"] == "list" {
        return summary(&paths, &paths.read()?);
    }
    if ordinary(&root.join(".fuul-translation-live-batch.json"))?.is_some() {
        return Err("close or recover the retained Gemini job first".into());
    }
    edit(&paths, input)
}

#[cfg(test)]
mod tests;
