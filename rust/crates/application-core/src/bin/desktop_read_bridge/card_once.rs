//! Isolated, one-shot, query-only card reader. No write session or account loader.
use fuul_storage_core::project_store::desktop_read::card::{project_card, source_card};
use std::path::PathBuf;

pub(super) fn run() -> Result<(), Box<dyn std::error::Error>> {
    let mut args = std::env::args_os().skip(2);
    let db = PathBuf::from(args.next().ok_or("missing database")?);
    if !db.is_absolute() || !db.is_file() {
        return Err("existing absolute database required".into());
    }
    let number = |arg: Option<std::ffi::OsString>| -> Result<i64, Box<dyn std::error::Error>> {
        Ok(arg
            .ok_or("missing identity")?
            .to_str()
            .ok_or("invalid identity")?
            .parse()?)
    };
    let account = number(args.next())?;
    let project = number(args.next())?;
    let source = args.next().map(|arg| number(Some(arg))).transpose()?;
    if args.next().is_some() {
        return Err("unexpected arguments".into());
    }
    let value = match source {
        Some(id) => source_card(&db, account, project, id)?,
        None => project_card(&db, account, project)?,
    };
    println!("{}", serde_json::to_string(&value)?);
    Ok(())
}
