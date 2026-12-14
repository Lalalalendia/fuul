//! R4a isolated writable-profile backup and offline recovery. No production install.
use fuul_storage_core::{archive, snapshot, Result};
use serde_json::{json, Value};
use std::io::{self, Write};
use std::path::Path;

#[path = "fuul_update_profile_lab/metadata.rs"]
mod metadata;
#[path = "fuul_update_profile_lab/recovery.rs"]
mod recovery;
#[path = "fuul_update_profile_lab/scope.rs"]
mod scope;

use scope::Scope;

fn backup(scope: &Scope) -> Result<Value> {
    scope.validate_backup_paths()?;
    let databases = snapshot::discover_databases(&scope.data)?;
    if !databases.iter().any(|(name, _)| name == "projects.sqlite3") {
        return Err("HOLD: twin projects database absent".into());
    }
    let signature = archive::source_signature(&scope.data)?;
    let target = scope.data.join("db_backups/db_m10_writable_twin.zip");
    let stage = scope.install.join(".fuul-profile-backup-stage");
    let time = chrono::DateTime::<chrono::Utc>::from(std::time::SystemTime::now()).to_rfc3339();
    let report = archive::create_backup(&scope.data, &stage, &target, "startup", &time, &time)?;
    if report["manifest"]["database_count"].as_u64() != Some(databases.len() as u64)
        || !report["cleanup_warning"].is_null()
        || archive::verify_archive(&target)? != report["manifest"]
        || archive::source_signature(&scope.data)? != signature
    {
        return Err("HOLD: writable twin backup verification failed".into());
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

fn main() -> Result<()> {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    if args.len() != 3 {
        return Err("expected explicit twin mode, absolute ROOT and OPERATION".into());
    }
    let managed = match args[0].to_str() {
        Some("--managed-profile-twin") => true,
        Some("--disposable-profile-twin") => false,
        _ => return Err("unsupported profile twin mode".into()),
    };
    if managed && !matches!(args[2].to_str(), Some("hold" | "checkpoint")) {
        return Err("managed twin permits only offline hold and checkpoint".into());
    }
    let scope = Scope::open(Path::new(&args[1]), managed)?;
    match args[2].to_str() {
        Some("hold") => hold(),
        Some(op) => {
            let receipt = match op {
                "backup" => backup(&scope)?,
                "checkpoint" => recovery::checkpoint(&scope, backup)?,
                "restore-db" => recovery::restore(&scope, recovery::Fault::None)?,
                "restore-db-fail" => recovery::restore(&scope, recovery::Fault::Error)?,
                "restore-db-interrupt" => recovery::restore(&scope, recovery::Fault::Exit)?,
                "recover-db" => recovery::recover(&scope)?,
                "restore-files-preview" => metadata::restore_preview(&scope)?,
                _ => return Err("unsupported writable twin operation".into()),
            };
            println!("{}", serde_json::to_string(&receipt)?);
            Ok(())
        }
        None => Err("invalid writable twin operation".into()),
    }
}
