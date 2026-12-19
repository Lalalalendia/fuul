//! Durable source admission fence. Scope owns all cooperative source leases.
use super::{metadata, scope};
use fuul_application_core::updater::{finalize_checkpointed_fixture, Version};
use fuul_storage_core::Result;
use serde::{de::DeserializeOwned, Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::BTreeMap;
use std::fs::{self, File, OpenOptions};
use std::io::{self, Read, Write};
use std::path::{Path, PathBuf};

const MAX_RECORD: u64 = 1024 * 1024;
const MAX_ARCHIVE: u64 = 1024 * 1024 * 1024;

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Plan {
    schema: u8,
    requested: String,
    databases: BTreeMap<String, metadata::Record>,
    archive: metadata::Record,
    manifest: metadata::Record,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Completion {
    schema: u8,
    requested: String,
    current: String,
    outcome: String,
    plan: metadata::Record,
}

fn pending(scope: &scope::Scope) -> PathBuf {
    scope.data.join(".fuul-managed-update-pending")
}

fn sync_directory(path: &Path) -> Result<()> {
    #[cfg(unix)]
    File::open(path)?.sync_all()?;
    #[cfg(not(unix))]
    let _ = path;
    Ok(())
}

fn write_record<T: Serialize>(root: &Path, name: &str, value: &T) -> Result<()> {
    let bytes = serde_json::to_vec(value)?;
    if bytes.len() as u64 > MAX_RECORD {
        return Err("HOLD: source fence record exceeds budget".into());
    }
    let mut file = OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(root.join(name))?;
    file.write_all(&bytes)?;
    file.sync_all()?;
    drop(file);
    sync_directory(root)
}

fn read_record<T: DeserializeOwned>(root: &Path, name: &str) -> Result<T> {
    if !scope::ordinary(root)?.is_dir() {
        return Err("HOLD: invalid source fence directory".into());
    }
    let path = root.join(name);
    let meta = scope::ordinary(&path)?;
    if !meta.is_file() || meta.len() > MAX_RECORD {
        return Err("HOLD: invalid source fence record".into());
    }
    let mut bytes = Vec::new();
    File::open(path)?
        .take(MAX_RECORD + 1)
        .read_to_end(&mut bytes)?;
    if bytes.len() as u64 > MAX_RECORD {
        return Err("HOLD: oversized source fence record".into());
    }
    Ok(serde_json::from_slice(&bytes)?)
}

fn manifest_digest(scope: &scope::Scope) -> Result<metadata::Record> {
    metadata::digest(
        &metadata::checkpoint_dir(scope).join("manifest.json"),
        MAX_RECORD,
    )
}

pub(super) fn begin(
    scope: &scope::Scope,
    version: Version,
    before: &BTreeMap<String, metadata::Record>,
) -> Result<()> {
    metadata::verify_live(scope)?;
    if &metadata::database_records(scope)? != before {
        return Err("HOLD: source databases changed before update fence".into());
    }
    let plan = Plan {
        schema: 1,
        requested: version.to_string(),
        databases: before.clone(),
        archive: metadata::digest(&metadata::archive(scope), MAX_ARCHIVE)?,
        manifest: manifest_digest(scope)?,
    };
    let root = pending(scope);
    fs::create_dir(&root)?;
    // Even an empty directory denies writer admission after a process exit.
    sync_directory(&scope.data)?;
    write_record(&root, "plan.json", &plan)
}

fn verified_plan(scope: &scope::Scope, version: Version) -> Result<metadata::Record> {
    let root = pending(scope);
    let plan: Plan = read_record(&root, "plan.json")?;
    if plan.schema != 1
        || plan.requested != version.to_string()
        || !plan.databases.contains_key("projects.sqlite3")
        || plan.databases != metadata::database_records(scope)?
        || plan.archive != metadata::digest(&metadata::archive(scope), MAX_ARCHIVE)?
        || plan.manifest != manifest_digest(scope)?
    {
        return Err("HOLD: source fence identity differs".into());
    }
    metadata::verify_live(scope)?;
    metadata::digest(&root.join("plan.json"), MAX_RECORD)
}

fn validated_current(record: &Completion, version: Version) -> Result<Version> {
    if record.schema != 1 || record.requested != version.to_string() {
        return Err("HOLD: source completion identity differs".into());
    }
    let current = Version::parse(&record.current)?;
    match record.outcome.as_str() {
        "installed" | "Confirmed" if current == version => Ok(current),
        "RolledBack" if current < version => Ok(current),
        _ => Err("HOLD: invalid source completion outcome".into()),
    }
}

fn archive_fence(scope: &scope::Scope) -> Result<()> {
    let backups = scope.data.join("db_backups");
    let target = backups.join(format!("m10-source-release{}", scope.suffix()));
    match fs::symlink_metadata(&target) {
        Err(error) if error.kind() == io::ErrorKind::NotFound => {}
        Err(error) => return Err(error.into()),
        Ok(_) => return Err("HOLD: source release evidence already exists".into()),
    }
    fs::rename(pending(scope), target)?;
    sync_directory(&backups)?;
    sync_directory(&scope.data)
}

pub(super) fn complete(
    scope: &scope::Scope,
    version: Version,
    outcome: &Value,
    interrupt: bool,
) -> Result<()> {
    scope.validate_release_paths()?;
    let record = Completion {
        schema: 1,
        requested: version.to_string(),
        current: outcome["version"]
            .as_str()
            .ok_or("missing completed version")?
            .to_owned(),
        outcome: outcome["outcome"]
            .as_str()
            .ok_or("missing completed outcome")?
            .to_owned(),
        plan: verified_plan(scope, version)?,
    };
    validated_current(&record, version)?;
    if record.outcome != "installed" && outcome["session_closed"] != true {
        return Err("HOLD: native session closure not proved".into());
    }
    write_record(&pending(scope), "completed.json", &record)?;
    if interrupt {
        // Explicit disposable fault injection after durable completion.
        std::process::exit(74);
    }
    archive_fence(scope)
}

pub(super) fn resume(scope: &scope::Scope, version: Version) -> Result<Value> {
    scope.validate_release_paths()?;
    let record: Completion = read_record(&pending(scope), "completed.json")?;
    let current = validated_current(&record, version)?;
    finalize_checkpointed_fixture(&scope.install, current, || {
        if verified_plan(scope, version).map_err(|error| error.to_string())? != record.plan {
            return Err("HOLD: source completion plan differs".into());
        }
        archive_fence(scope).map_err(|error| error.to_string())
    })?;
    Ok(json!({
        "outcome":"released", "version":current.to_string(),
        "requested":version.to_string(), "source_unchanged":true,
        "production_authority":false
    }))
}
