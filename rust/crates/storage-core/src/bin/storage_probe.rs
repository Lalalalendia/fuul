//! Test-only adapter for synthetic Python-created databases.
use fuul_storage_core::{inspect_startup, list_source_chapters, Result};
use std::{env, path::PathBuf};

fn main() -> Result<()> {
    let args = env::args_os().skip(1).collect::<Vec<_>>();
    if args.len() != 3 {
        return Err("usage: storage-probe guard <data-dir> <build> | chapters <database> <source-id> | snapshot <data-dir> <new-stage>".into());
    }
    let path = PathBuf::from(&args[1]);
    let arg = args[2].to_str().ok_or("invalid UTF-8 argument")?;
    let output = match args[0].to_str() {
        Some("guard") => inspect_startup(&path, arg)?,
        Some("chapters") => serde_json::to_value(list_source_chapters(&path, arg.parse()?)?)?,
        Some("snapshot") => fuul_storage_core::snapshot::stage_databases(&path, &PathBuf::from(&args[2]))?,
        _ => return Err("invalid command".into()),
    };
    println!("{}", serde_json::to_string(&output)?);
    Ok(())
}
