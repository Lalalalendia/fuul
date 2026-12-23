//! Review public catalog, explicitly admit selected missing indices, append only.
#[path = "public_source/execution.rs"]
mod execution;
#[path = "public_source/monitor.rs"]
mod monitor;
#[path = "public_source/queue.rs"]
mod queue;
#[path = "public_source/recollect.rs"]
mod recollect;
#[path = "public_source/review.rs"]
mod review;

use crate::workspace::{
    paths::check,
    rulate_job::{identity, request},
};
use fuul_storage_core::{project_store::workspace_exchange::Scope, Result};
use std::{ffi::OsStr, path::Path};

pub(super) fn tick(root: &Path) -> Result<()> {
    check(root)?;
    monitor::tick(&root.canonicalize()?)
}

pub(super) fn run(
    mode: &str,
    root: &Path,
    owner: &OsStr,
    project: &OsStr,
    source: &OsStr,
) -> Result<()> {
    check(root)?;
    let root = root.canonicalize()?;
    let scope = Scope {
        account: identity(owner)?,
        project: identity(project)?,
        source: identity(source)?,
    };
    if mode == "--workspace-source-monitor" {
        return monitor::run(&root, scope);
    }
    if mode == "--workspace-source-recollect" {
        return recollect::run(&root, scope, request()?);
    }
    let req: review::Request = request()?;
    let queued = matches!(
        mode,
        "--workspace-auto-source-review" | "--workspace-auto-source-collect"
    );
    if queued != req.queue.is_some() {
        return Err("explicit queue-bound source admission required".into());
    }
    match mode {
        "--workspace-source-review" | "--workspace-auto-source-review" => {
            review::run(&root, scope, req)
        }
        "--workspace-source-collect" | "--workspace-auto-source-collect" => {
            execution::collect(&root, scope, req)
        }
        _ => Err("invalid source operation".into()),
    }
}
