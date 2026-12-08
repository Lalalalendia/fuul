//! Test-only adapter for synthetic Python-created databases.
use fuul_storage_core::{inspect_startup, list_source_chapters, Result};
use std::{env, path::PathBuf};

fn main() -> Result<()> {
    let args = env::args_os().skip(1).collect::<Vec<_>>();
    if args.first().and_then(|v| v.to_str()) == Some("archive") {
        if args.len() != 7 {
            return Err(
                "archive <data-dir> <new-stage> <new-zip> <reason> <utc-time> <local-time>".into(),
            );
        }
        let value = fuul_storage_core::archive::create_backup(
            &PathBuf::from(&args[1]),
            &PathBuf::from(&args[2]),
            &PathBuf::from(&args[3]),
            args[4].to_str().ok_or("invalid reason")?,
            args[5].to_str().ok_or("invalid UTC timestamp")?,
            args[6].to_str().ok_or("invalid local timestamp")?,
        )?;
        println!("{}", serde_json::to_string(&value)?);
        return Ok(());
    }
    if args.first().and_then(|v| v.to_str()) == Some("inspect-archive") {
        if args.len() != 2 {
            return Err("inspect-archive <zip>".into());
        }
        println!(
            "{}",
            serde_json::to_string(&fuul_storage_core::archive::verify_archive(
                &PathBuf::from(&args[1])
            )?)?
        );
        return Ok(());
    }
    if args.len() != 3 {
        return Err("usage: storage-probe guard <data-dir> <build> | chapters <database> <source-id> | snapshot <data-dir> <new-stage>".into());
    }
    let path = PathBuf::from(&args[1]);
    let arg = args[2].to_str().ok_or("invalid UTF-8 argument")?;
    let output = match args[0].to_str() {
        Some("guard") => inspect_startup(&path, arg)?,
        Some("chapters") => serde_json::to_value(list_source_chapters(&path, arg.parse()?)?)?,
        Some("snapshot") => {
            fuul_storage_core::snapshot::stage_databases(&path, &PathBuf::from(&args[2]))?
        }
        _ => return Err("invalid command".into()),
    };
    println!("{}", serde_json::to_string(&output)?);
    Ok(())
}
