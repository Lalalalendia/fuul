//! Separate admission paths for durable publication and source queues.
#[path = "automation.rs"]
mod automation;
#[path = "boosty.rs"]
mod boosty;
#[path = "erolate_jobs.rs"]
mod erolate_jobs;
#[path = "network_scan.rs"]
mod network_scan;
#[path = "public_source.rs"]
mod public_source;

use fuul_storage_core::Result;
use std::{ffi::OsString, path::Path};

pub(super) fn run(mode: &str, args: &[OsString]) -> Result<()> {
    match (mode, args) {
        ("--linked-network-scan", [root, driver]) => {
            network_scan::run(Path::new(root), Path::new(driver))
        }
        ("--workspace-boosty-accounts", [root]) => boosty::accounts(Path::new(root)),
        (
            "--workspace-erolate"
            | "--workspace-erolate-ad-apply"
            | "--workspace-erolate-ad-reconcile"
            | "--workspace-erolate-ad-batch"
            | "--workspace-erolate-sync",
            _,
        ) => erolate_jobs::run(mode, args),
        ("--workspace-boosty-profile" | "--workspace-boosty-check", [root, account, driver]) => {
            boosty::account_job(mode, Path::new(root), account, Path::new(driver))
        }
        ("--workspace-boosty-publish", [root, owner, project, driver]) => {
            boosty::publish(Path::new(root), owner, project, Path::new(driver))
        }
        ("--workspace-source-monitor-tick", [root]) => public_source::tick(Path::new(root)),
        ("--workspace-auto", [root, account]) => automation::local(Path::new(root), account),
        ("--workspace-auto-run", [root, account, driver]) => {
            automation::execute(Path::new(root), account, Path::new(driver))
        }
        (
            "--workspace-source-review"
            | "--workspace-source-monitor"
            | "--workspace-source-collect"
            | "--workspace-source-recollect"
            | "--workspace-auto-source-review"
            | "--workspace-auto-source-collect",
            [root, owner, project, source],
        ) => public_source::run(mode, Path::new(root), owner, project, source),
        _ => Err("invalid preparation or publication queue operation scope".into()),
    }
}
