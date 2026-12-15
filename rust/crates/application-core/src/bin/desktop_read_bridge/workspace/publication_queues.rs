//! Separate admission paths for the two durable publication queues.
#[path = "automation.rs"]
mod automation;
#[path = "boosty.rs"]
mod boosty;

use fuul_storage_core::Result;
use std::{ffi::OsString, path::Path};

pub(super) fn run(mode: &str, args: &[OsString]) -> Result<()> {
    match (mode, args) {
        ("--workspace-boosty-accounts", [root]) => boosty::accounts(Path::new(root)),
        ("--workspace-boosty-profile" | "--workspace-boosty-check", [root, account, driver]) => {
            boosty::account_job(mode, Path::new(root), account, Path::new(driver))
        }
        ("--workspace-boosty-publish", [root, owner, project, driver]) => {
            boosty::publish(Path::new(root), owner, project, Path::new(driver))
        }
        ("--workspace-auto", [root, account]) => automation::local(Path::new(root), account),
        ("--workspace-auto-run", [root, account, driver]) => {
            automation::execute(Path::new(root), account, Path::new(driver))
        }
        _ => Err("invalid publication queue operation scope".into()),
    }
}
