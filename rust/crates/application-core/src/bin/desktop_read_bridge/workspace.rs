//! Import an explicitly selected, closed legacy data directory into a private
//! local preview workspace. Never open the source database through SQLite.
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
#[path = "workspace/rulate_publish.rs"]
mod rulate_publish;
#[path = "workspace/rulate_session.rs"]
mod rulate_session;
#[path = "workspace/rulate_sync.rs"]
mod rulate_sync;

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
        ("--rulate-auth", [root, account, driver]) => {
            return rulate_auth::run(Path::new(root), account, Path::new(driver));
        }
        ("--rulate-publish", [root, account, project, driver]) => {
            return rulate_publish::run(Path::new(root), account, project, Path::new(driver));
        }
        ("--rulate-sync-toc", [root, account, project, driver]) => {
            return rulate_sync::run(Path::new(root), account, project, Path::new(driver));
        }
        _ => return Err("Invalid local workspace operation".into()),
    }
    println!("workspace ready");
    Ok(())
}
