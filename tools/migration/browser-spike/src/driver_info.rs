//! Describe the actual resolved driver without installing or opening a browser.
use super::Result;
use playwright_rs::server::driver::get_driver_executable;
use serde_json::json;
use std::{path::Path, process::Command};

fn version(binary: &Path, args: &[&std::ffi::OsStr]) -> Result<String> {
    let output = Command::new(binary).args(args).output()?;
    if !output.status.success() {
        return Err("driver version command failed".into());
    }
    Ok(String::from_utf8(output.stdout)?.trim().to_owned())
}

pub(super) fn report() -> Result<()> {
    let (node, cli) = get_driver_executable()?;
    let node = node.canonicalize()?;
    let cli = cli.canonicalize()?;
    let flag = std::ffi::OsStr::new("--version");
    let node_version = version(&node, &[flag])?;
    let playwright_version = version(&node, &[cli.as_os_str(), flag])?;
    if node_version != "v26.13.1" || playwright_version != "Version 1.65.2" {
        return Err("unexpected pinned Playwright driver version".into());
    }
    println!("{}", json!({
        "node":node,"cli":cli,"node_version":node_version,
        "playwright_version":playwright_version
    }));
    Ok(())
}
