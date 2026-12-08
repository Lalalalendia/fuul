//! Test-only executable: requires an explicitly marked disposable profile.
use fuul_storage_core::{
    restore::{recover_offline, restore_offline},
    Result,
};
use std::{env, path::PathBuf};
fn main() -> Result<()> {
    let args = env::args_os().skip(1).collect::<Vec<_>>();
    if args.len() < 2 {
        return Err("restore_probe recover <profile> | apply <profile> <zip> <mode>".into());
    }
    let root = PathBuf::from(&args[1]);
    if std::fs::read(root.join(".fuul-test-profile"))? != b"disposable\n" {
        return Err("probe requires a marked disposable test profile".into());
    }
    let result = match args[0].to_str() {
        Some("recover") if args.len() == 2 => recover_offline(&root)?,
        Some("apply") if args.len() == 4 => {
            let mode = args[3].to_str().ok_or("invalid test mode")?;
            restore_offline(&root, &PathBuf::from(&args[2]), 128 * 1024 * 1024, |n| {
                if n == 1 && mode == "crash" {
                    std::process::exit(73);
                }
                if n == 2 && mode == "fail" {
                    return Err("injected replacement error".into());
                }
                Ok(())
            })?
        }
        _ => return Err("invalid restore probe command".into()),
    };
    println!("{}", serde_json::to_string(&result)?);
    Ok(())
}
