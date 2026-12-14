//! Standalone signed installation lab launcher, never placed in current/.
use fuul_application_core::updater::{run_installed_lab, Version};
use std::path::PathBuf;

const USAGE: &str = "usage: fuul_update_install --installed-fixture OP [VERSION] | --disposable-installation ROOT OP [VERSION]";

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    let (root, command) = match args.as_slice() {
        [mode, root, rest @ ..] if mode == "--disposable-installation" => {
            (PathBuf::from(root), rest)
        }
        [mode, rest @ ..] if mode == "--installed-fixture" => {
            let executable = std::env::current_exe()?;
            let parent = executable.parent().ok_or("launcher parent absent")?;
            (parent.to_path_buf(), rest)
        }
        _ => return Err(USAGE.into()),
    };
    if !root.is_absolute() || !(1..=2).contains(&command.len()) {
        return Err(USAGE.into());
    }
    let op = command[0].to_str().ok_or("invalid operation")?;
    let version = command
        .get(1)
        .map(|arg| Version::parse(arg.to_str().ok_or("invalid version")?))
        .transpose()?;
    let receipt = run_installed_lab(&root, op, version)?;
    println!("{}", serde_json::to_string(&receipt)?);
    Ok(())
}
