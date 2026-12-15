//! Review public catalog, explicitly admit selected missing indices, append only.
#[path = "public_source/execution.rs"]
mod execution;
#[path = "public_source/review.rs"]
mod review;

use super::{
    paths::check,
    rulate_job::{identity, request},
};
use fuul_storage_core::{project_store::workspace_exchange::Scope, Result};
use std::{ffi::OsStr, path::Path};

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
    let req: review::Request = request()?;
    if mode == "--workspace-source-review" {
        return review::run(&root, scope, req);
    }
    execution::collect(&root, scope, req)
}
