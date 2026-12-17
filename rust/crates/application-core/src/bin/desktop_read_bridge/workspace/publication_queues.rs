//! Separate admission paths for durable publication and source queues.
#[path = "automation.rs"]
mod automation;
#[path = "boosty.rs"]
mod boosty;
#[path = "erolate_ad_batch.rs"]
mod erolate_ad_batch;
#[path = "erolate_ad_job.rs"]
mod erolate_ad_job;
#[path = "erolate_local.rs"]
mod erolate_local;
#[path = "erolate_sync.rs"]
mod erolate_sync;
#[path = "public_source.rs"]
mod public_source;

use fuul_storage_core::Result;
use std::{ffi::OsString, path::Path};

pub(super) fn run(mode: &str, args: &[OsString]) -> Result<()> {
    match (mode, args) {
        ("--workspace-boosty-accounts", [root]) => boosty::accounts(Path::new(root)),
        ("--workspace-erolate", [root, account]) => erolate_local::run(Path::new(root), account),
        (
            "--workspace-erolate-ad-apply" | "--workspace-erolate-ad-reconcile",
            [root, account, project, driver],
        ) => erolate_ad_job::run(
            Path::new(root),
            account,
            project,
            Path::new(driver),
            mode == "--workspace-erolate-ad-reconcile",
        ),
        ("--workspace-erolate-ad-batch", [root, account, driver]) => {
            erolate_ad_batch::run(Path::new(root), account, Path::new(driver))
        }
        ("--workspace-erolate-sync", [root, account, driver]) => {
            erolate_sync::run(Path::new(root), account, Path::new(driver))
        }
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
            | "--workspace-auto-source-review"
            | "--workspace-auto-source-collect",
            [root, owner, project, source],
        ) => public_source::run(mode, Path::new(root), owner, project, source),
        _ => Err("invalid preparation or publication queue operation scope".into()),
    }
}
