//! Standalone signed installation lab launcher, never placed in current/.
use fuul_application_core::updater::{run_installed_lab, Version};
use std::path::Path;

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    if !(args.len() == 3 || args.len() == 4) || args[0] != "--disposable-installation" {
        return Err("usage: fuul_update_install --disposable-installation ROOT install|update|probe|run|update-run|run-update [VERSION]".into());
    }
    let root = Path::new(&args[1]);
    if !root.is_absolute() {
        return Err("absolute disposable root required".into());
    }
    let op = args[2].to_str().ok_or("invalid operation")?;
    let version = args
        .get(3)
        .map(|arg| Version::parse(arg.to_str().ok_or("invalid version")?))
        .transpose()?;
    let receipt = run_installed_lab(root, op, version)?;
    println!("{}", serde_json::to_string(&receipt)?);
    Ok(())
}
