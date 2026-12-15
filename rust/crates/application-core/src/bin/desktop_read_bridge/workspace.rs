//! Import an explicitly selected, closed legacy data directory into a private
//! local preview workspace. Never open the source database through SQLite.
#[path = "workspace/automation.rs"]
mod automation;
#[path = "workspace/boosty.rs"]
mod boosty;
#[path = "workspace/copy_workspace.rs"]
mod copy_workspace;
#[path = "workspace/paths.rs"]
mod paths;
#[path = "workspace/rulate_auth.rs"]
mod rulate_auth;
#[path = "workspace/rulate_job.rs"]
mod rulate_job;
#[path = "workspace/rulate_session.rs"]
mod rulate_session;
#[path = "workspace/rulate_administration.rs"]
mod rulate_administration;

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
        ("--workspace-boosty-accounts", [root]) => {
            return boosty::accounts(Path::new(root));
        }
        ("--workspace-boosty-profile" | "--workspace-boosty-check", [root, account, driver]) => {
            return boosty::account_job(mode, Path::new(root), account, Path::new(driver));
        }
        ("--workspace-boosty-publish", [root, owner, project, driver]) => {
            return boosty::publish(Path::new(root), owner, project, Path::new(driver));
        }
        ("--workspace-auto", [root, account]) => {
            return automation::local(Path::new(root), account);
        }
        ("--workspace-auto-run", [root, account, driver]) => {
            return automation::execute(Path::new(root), account, Path::new(driver));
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
