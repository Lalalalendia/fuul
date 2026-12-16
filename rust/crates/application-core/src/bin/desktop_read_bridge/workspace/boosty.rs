//! Ordinary workspace Boosty operations share the verified backup/write lease.
#[path = "boosty/account_check.rs"]
mod account_check;
#[path = "boosty/accounts.rs"]
mod accounts;
#[path = "boosty/clock.rs"]
mod clock;
#[path = "boosty/environment.rs"]
mod environment;
#[path = "boosty/evidence.rs"]
mod evidence;
#[path = "boosty/queue.rs"]
mod queue;
#[path = "boosty/queue_admission.rs"]
mod queue_admission;

use crate::workspace::{paths::check, rulate_job::identity};
use fuul_storage_core::Result;
use std::{ffi::OsStr, path::Path};

pub(super) fn accounts(root: &Path) -> Result<()> {
    check(root)?;
    accounts::run(&root.canonicalize()?)
}

pub(super) fn account_job(
    mode: &str,
    root: &Path,
    account_id: &OsStr,
    driver: &Path,
) -> Result<()> {
    check(root)?;
    let root = root.canonicalize()?;
    let id = identity(account_id)?;
    if mode == "--workspace-boosty-profile" {
        return accounts::manual(&root, id, driver);
    }
    account_check::check_account(&root, id, driver)
}

pub(super) fn publish(root: &Path, owner: &OsStr, project: &OsStr, driver: &Path) -> Result<()> {
    check(root)?;
    queue::run(
        &root.canonicalize()?,
        identity(owner)?,
        identity(project)?,
        driver,
    )
}
