//! Open an explicitly selected user profile in place, or import an isolated
//! copy for the legacy preview/fixture tests.
#[path = "workspace/chrome_driver.rs"]
mod chrome_driver;
#[path = "workspace/copy_workspace.rs"]
mod copy_workspace;
#[path = "workspace/live_workspace.rs"]
mod live_workspace;
#[path = "workspace/network_scan.rs"]
mod network_scan;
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
        ("--attach-live-workspace", [root, consent]) if consent == "OPEN_EXISTING_PROFILE" => {
            live_workspace::attach(Path::new(root))?
        }
        ("--check-workspace", [target]) => check(Path::new(target))?,
        ("--prepare-rulate-driver", [root, chrome_version]) => {
            return chrome_driver::run(Path::new(root), chrome_version);
        }
        (
            "--workspace-boosty-accounts"
            | "--workspace-boosty-profile"
            | "--workspace-erolate"
            | "--workspace-erolate-sync"
            | "--workspace-erolate-ad-apply"
            | "--workspace-erolate-ad-reconcile"
            | "--workspace-erolate-ad-batch"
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
        ("--linked-network-scan", [root, driver]) => {
            return network_scan::run(Path::new(root), Path::new(driver));
        }
        ("--rulate-auth", [root, account, driver]) => {
            return rulate_auth::run(Path::new(root), account, Path::new(driver));
        }
        (
            "--rulate-publish"
            | "--rulate-sync-toc"
            | "--rulate-import-books"
            | "--rulate-ad-settings"
            | "--rulate-ads-review"
            | "--rulate-ads"
            | "--rulate-bulk-ads-review"
            | "--rulate-bulk-ads"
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
