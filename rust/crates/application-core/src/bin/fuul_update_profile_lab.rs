//! R4a isolated writable-profile backup and offline recovery. No production install.
use fuul_application_core::updater::Version;
use fuul_storage_core::{archive, snapshot, Result};
use serde_json::{json, Value};
use std::io::{self, Write};
use std::path::Path;

#[path = "fuul_update_profile_lab/fence.rs"]
mod fence;
#[path = "fuul_update_profile_lab/managed_update.rs"]
mod managed_update;
#[path = "fuul_update_profile_lab/metadata.rs"]
mod metadata;
#[path = "fuul_update_profile_lab/recovery.rs"]
mod recovery;
#[path = "fuul_update_profile_lab/scope.rs"]
mod scope;

use scope::Scope;

fn backup(scope: &Scope, closed: bool) -> Result<Value> {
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

fn hold() -> Result<()> {
    println!("FUUL writable twin leases held");
    io::stdout().flush()?;
    let mut line = String::new();
    if io::stdin().read_line(&mut line)? != 0 {
        return Err("only EOF releases the twin lease".into());
    }
    Ok(())
}

fn managed_mode(mode: &str, op: &str) -> Result<bool> {
    match mode {
        "--disposable-profile-twin" => Ok(false),
        "--managed-profile-twin" if matches!(op, "hold" | "checkpoint") => Ok(true),
        "--managed-profile-twin" => {
            Err("managed twin permits only offline hold and checkpoint".into())
        }
        _ => Err("unsupported profile twin mode".into()),
    }
}

fn dispatch(scope: &Scope, op: &str) -> Result<Value> {
    match op {
        "backup" => backup(scope, false),
        "checkpoint" => recovery::checkpoint(scope, |scope| backup(scope, true)),
        "restore-db" => recovery::restore(scope, recovery::Fault::None),
        "restore-db-fail" => recovery::restore(scope, recovery::Fault::Error),
        "restore-db-interrupt" => recovery::restore(scope, recovery::Fault::Exit),
        "recover-db" => recovery::recover(scope),
        "restore-files-preview" => metadata::restore_preview(scope),
        _ => Err("unsupported writable twin operation".into()),
    }
}

fn versioned(args: &[std::ffi::OsString]) -> Result<Value> {
    let op = args[2].to_str().ok_or("invalid managed update operation")?;
    let version = Version::parse(args[3].to_str().ok_or("invalid version")?)?;
    let mut scope = Scope::open(Path::new(&args[1]), true)?;
    scope.select_version(version);
    if op == "checkpoint-release" {
        return fence::resume(&scope, version);
    }
    let interrupt = op == "checkpoint-update-interrupt-release";
    let operation = if interrupt { "checkpoint-update" } else { op };
    managed_update::run(&scope, operation, version, interrupt, |scope| {
        recovery::checkpoint(scope, |scope| backup(scope, true))
    })
}

fn main() -> Result<()> {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    if args.len() == 4 && args[0] == "--managed-profile-twin" {
        println!("{}", serde_json::to_string(&versioned(&args)?)?);
        return Ok(());
    }
    if args.len() != 3 {
        return Err("expected explicit twin mode, absolute ROOT and OPERATION".into());
    }
    let op = args[2].to_str().ok_or("invalid writable twin operation")?;
    let mode = args[0].to_str().ok_or("unsupported profile twin mode")?;
    let scope = Scope::open(Path::new(&args[1]), managed_mode(mode, op)?)?;
    if op == "hold" {
        return hold();
    }
    let receipt = dispatch(&scope, op)?;
    println!("{}", serde_json::to_string(&receipt)?);
    Ok(())
}
