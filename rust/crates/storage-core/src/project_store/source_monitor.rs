//! Scoped source monitor. Recovery takes place under the existing writer lease.
mod catalog;
mod intent;
mod monitor_flag;
mod review;
mod settlement;

use super::{base::ProjectStore, workspace_exchange::check_workspace_with_writer};
use crate::{monitor_journal, Result};
use std::{fs::File, path::Path};

pub(super) use monitor_flag::set_monitor_flag;
pub use review::{due_scopes, review};
pub(super) use settlement::{save, save_failure};

pub(super) fn recover_pending(root: &Path, lease: &File) -> Result<()> {
    if monitor_journal::pending(root)? {
        check_workspace_with_writer(root, lease)?;
        if super::glossary_ops::manual_pending(root)? {
            return Err("contradictory pending profile transactions".into());
        }
        let mut store = ProjectStore::open_existing(&root.join("projects.sqlite3"))?;
        settlement::recover(&mut store, root)?;
    }
    Ok(())
}

#[cfg(test)]
mod flag_tests;
#[cfg(test)]
mod tests;
