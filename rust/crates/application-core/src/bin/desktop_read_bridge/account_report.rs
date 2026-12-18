//! One-shot account reports. The database is always query-only.
use fuul_storage_core::project_store::desktop_read::account_reports;
use std::{path::PathBuf, time::SystemTime};

pub(super) fn run() -> Result<(), Box<dyn std::error::Error>> {
    let mut args = std::env::args_os().skip(2);
    let db = PathBuf::from(args.next().ok_or("missing database")?);
    if !db.is_absolute() || !db.is_file() {
        return Err("existing absolute database required".into());
    }
    let account: i64 = args
        .next()
        .ok_or("missing account")?
        .to_str()
        .ok_or("invalid account")?
        .parse()?;
    let operation = args.next().ok_or("missing report operation")?;
    let value = match operation.to_str() {
        Some("stats") => account_reports::statistics(&db, account)?,
        Some("export") => {
            let path = PathBuf::from(args.next().ok_or("missing output file")?);
            let now = chrono::DateTime::<chrono::Utc>::from(SystemTime::now())
                .to_rfc3339_opts(chrono::SecondsFormat::Secs, false);
            account_reports::export(&db, account, &path, &now)?
        }
        _ => return Err("invalid report operation".into()),
    };
    if args.next().is_some() {
        return Err("unexpected report arguments".into());
    }
    println!("{}", serde_json::to_string(&value)?);
    Ok(())
}
