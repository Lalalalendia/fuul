//! Import an explicitly selected, closed legacy data directory into a private
//! local preview workspace. Never open the source database through SQLite.
#[path = "workspace/copy_workspace.rs"]
mod copy_workspace;
#[path = "workspace/erolate_ad_batch.rs"]
mod erolate_ad_batch;
#[path = "workspace/erolate_ad_job.rs"]
mod erolate_ad_job;
#[path = "workspace/erolate_sync.rs"]
mod erolate_sync;
#[path = "workspace/paths.rs"]
mod paths;
#[path = "workspace/publication_queues.rs"]
mod publication_queues;
#[path = "workspace/rulate_administration.rs"]
mod rulate_administration;
#[path = "workspace/rulate_auth.rs"]
mod rulate_auth;
#[path = "workspace/rulate_job.rs"]
mod rulate_job;
#[path = "workspace/rulate_session.rs"]
mod rulate_session;

use paths::check;

use fuul_storage_core::Result;
use std::path::Path;

pub(super) fn run(mode: &str) -> Result<()> {
    let args: Vec<_> = std::env::args_os().skip(2).collect();
    match (mode, args.as_slice()) {
        ("--import-workspace", [source, target]) => {
            copy_workspace::run(Path::new(source), Path::new(target))?
        }
        ("--check-workspace", [target]) => check(Path::new(target))?,
        (
            "--workspace-boosty-accounts"
            | "--workspace-boosty-profile"
            | "--workspace-erolate"
            | "--workspace-boosty-check"
            | "--workspace-boosty-publish"
            | "--workspace-auto"
            | "--workspace-auto-run"
            | "--workspace-source-review"
            | "--workspace-source-monitor"
            | "--workspace-source-monitor-tick"
            | "--workspace-source-collect"
            | "--workspace-auto-source-review"
            | "--workspace-auto-source-collect",
            _,
        ) => {
            return publication_queues::run(mode, &args);
        }
        (
            "--workspace-erolate-ad-apply" | "--workspace-erolate-ad-reconcile",
            [root, account, project, driver],
        ) => {
            return erolate_ad_job::run(
                Path::new(root),
                account,
                project,
                Path::new(driver),
                mode == "--workspace-erolate-ad-reconcile",
            );
        }
        ("--workspace-erolate-ad-batch", [root, account, driver]) => {
            return erolate_ad_batch::run(Path::new(root), account, Path::new(driver));
        }
        ("--workspace-erolate-sync", [root, account, driver]) => {
            return erolate_sync::run(Path::new(root), account, Path::new(driver));
        }
        ("--rulate-auth", [root, account, driver]) => {
            return rulate_auth::run(Path::new(root), account, Path::new(driver));
        }
        (
            "--rulate-publish"
            | "--rulate-sync-toc"
            | "--rulate-ad-settings"
            | "--rulate-ads-review"
            | "--rulate-ads"
            | "--rulate-reupload-review"
            | "--rulate-reupload",
            _,
        ) => {
            return rulate_administration::run(mode, &args);
        }
        _ => return Err("Invalid local workspace operation".into()),
    }
    println!("workspace ready");
    Ok(())
}
