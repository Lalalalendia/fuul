//! All Erolate operations share a dedicated, bounded command dispatcher.
#[path = "erolate_ad_batch.rs"]
mod erolate_ad_batch;
#[path = "erolate_ad_job.rs"]
mod erolate_ad_job;
#[path = "erolate_local.rs"]
mod erolate_local;
#[path = "erolate_sync.rs"]
mod erolate_sync;

use fuul_storage_core::Result;
use std::{ffi::OsString, path::Path};

pub(super) fn run(mode: &str, args: &[OsString]) -> Result<()> {
    match (mode, args) {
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
        _ => Err("invalid Erolate operation scope".into()),
    }
}
