//! Native auto-mode bridge; local queue management is separate from network execution.
#[path = "automation/book.rs"]
mod book;
#[path = "automation/execution.rs"]
mod execution;
#[path = "automation/journal.rs"]
mod journal;
#[path = "automation/local.rs"]
mod local;
#[path = "automation/worker.rs"]
mod worker;

use crate::workspace::{paths::check, rulate_job::identity};
use fuul_storage_core::Result;
use std::{ffi::OsStr, path::Path};

pub(super) fn local(root: &Path, owner: &OsStr) -> Result<()> {
    check(root)?;
    local::run(&root.canonicalize()?, identity(owner)?)
}

pub(super) fn execute(root: &Path, owner: &OsStr, driver: &Path) -> Result<()> {
    worker::run(root, owner, driver)
}
