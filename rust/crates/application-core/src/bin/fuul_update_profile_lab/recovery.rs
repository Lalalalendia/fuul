//! Use the existing M06 restore transaction and retain its recovery journal.
use super::{metadata, scope::Scope};
use fuul_storage_core::{archive, restore, snapshot, Result};
use serde_json::{json, Value};
use std::collections::BTreeSet;

const MAX_RESTORE: u64 = 1024 * 1024 * 1024;

pub(super) enum Fault {
    None,
    Error,
    Exit,
}

pub(super) fn backup(scope: &Scope, closed: bool) -> Result<Value> {
    scope.validate_backup_paths()?;
    let databases = snapshot::discover_databases(&scope.data)?;
    if !databases.iter().any(|(name, _)| name == "projects.sqlite3") {
        return Err("HOLD: twin projects database absent".into());
    }
    let signature = archive::source_signature(&scope.data)?;
    let target = metadata::archive(scope);
    let stage = scope.install.join(".fuul-profile-backup-stage");
    let time = chrono::DateTime::<chrono::Utc>::from(std::time::SystemTime::now()).to_rfc3339();
    let create = if closed {
        archive::create_closed_backup
    } else {
        archive::create_backup
    };
    let report = create(&scope.data, &stage, &target, "startup", &time, &time)?;
    if report["manifest"]["database_count"].as_u64() != Some(databases.len() as u64) {
        return Err("HOLD: writable twin database count differs".into());
    }
    if !report["cleanup_warning"].is_null() {
        return Err("HOLD: writable twin backup cleanup failed".into());
    }
    if archive::verify_archive(&target)? != report["manifest"] {
        return Err("HOLD: writable twin backup readback differs".into());
    }
    if report["manifest"]["source_signature"] != signature
        || archive::source_signature(&scope.data)? != signature
    {
        return Err("HOLD: writable twin source signature changed".into());
    }
    Ok(json!({
        "outcome": "verified_database_backup",
        "database_count": databases.len(),
        "archive": target,
        "production_authority": false,
        "install_supported": false
    }))
}

fn closed_databases(scope: &Scope) -> Result<BTreeSet<String>> {
    let mut names = BTreeSet::new();
    for (name, path) in snapshot::discover_databases(&scope.data)? {
        snapshot::verify_closed_database(&path)?;
        names.insert(name);
    }
    if !names.contains("projects.sqlite3") {
        return Err("HOLD: projects database missing".into());
    }
    Ok(names)
}

fn matched_archive(scope: &Scope) -> Result<()> {
    let expected = closed_databases(scope)?;
    let manifest = archive::verify_archive(&metadata::archive(scope))?;
    let actual = manifest["databases"]
        .as_array()
        .ok_or("missing checkpoint database inventory")?
        .iter()
        .map(|entry| {
            entry["path"]
                .as_str()
                .map(str::to_owned)
                .ok_or("invalid checkpoint database path")
        })
        .collect::<std::result::Result<BTreeSet<_>, _>>()?;
    if actual != expected {
        return Err("HOLD: current database inventory differs from checkpoint".into());
    }
    metadata::verify(scope)
}

pub(super) fn checkpoint(scope: &Scope) -> Result<Value> {
    scope.validate_backup_paths()?;
    closed_databases(scope)?;
    let mut receipt = backup(scope, true)?;
    receipt["metadata"] = metadata::capture(scope)?;
    metadata::verify(scope)?;
    receipt["outcome"] = json!("verified_closed_profile_checkpoint");
    Ok(receipt)
}

pub(super) fn restore(scope: &Scope, fault: Fault) -> Result<Value> {
    scope.validate_backup_paths()?;
    matched_archive(scope)?;
    let result = restore::restore_offline(
        &scope.data,
        &metadata::archive(scope),
        MAX_RESTORE,
        |count| {
            if count == 1 {
                match fault {
                    Fault::None => {}
                    Fault::Error => return Err("injected disposable restore error".into()),
                    Fault::Exit => std::process::exit(73),
                }
            }
            Ok(())
        },
    )?;
    Ok(json!({
        "outcome":"verified_database_restore","restore":result,
        "live_metadata_replaced":false,"production_authority":false,"install_supported":false
    }))
}

pub(super) fn recover(scope: &Scope) -> Result<Value> {
    scope.validate_recovery_paths()?;
    metadata::verify(scope)?;
    // During an interrupted rename a live database can temporarily be absent.
    // The existing journal, not rediscovery of the live set, owns recovery.
    let result = restore::recover_offline(&scope.data)?;
    Ok(json!({
        "outcome":"verified_database_recovery","restore":result,
        "live_metadata_replaced":false,"production_authority":false,"install_supported":false
    }))
}
