//! Read-only snapshots for an ordinary workspace or the existing writer lease.
pub use super::erolate_ad_targets::{MAX_AD_PROJECTS, MAX_AD_TASKS};
use super::{erolate_ad_plan as plan, erolate_schema as schema};
use crate::{open_read_only, project_store::workspace_exchange::check_workspace, Result};
use rusqlite::Connection;
use serde_json::Value;
use std::path::Path;

pub(in crate::project_store) fn review_scoped(
    root: &Path,
    main: &Connection,
    owner: i64,
    link: i64,
    mode: &str,
    ids: &[i64],
) -> Result<Value> {
    let ledger = schema::read(root)?.ok_or("initialize Erolate ledger first")?;
    let mt = main.unchecked_transaction()?;
    let lt = ledger.unchecked_transaction()?;
    if !schema::ready(&lt)? {
        return Err("initialize Erolate ledger first".into());
    }
    let value = plan::plan(&mt, &lt, owner, link, mode, ids)?;
    lt.commit()?;
    mt.commit()?;
    Ok(value)
}

pub fn ad_preview(root: &Path, owner: i64, link: i64, mode: &str, ids: &[i64]) -> Result<Value> {
    plan::validate_selection(mode, ids)?;
    let root = check_workspace(root)?;
    let main = open_read_only(&root.join("projects.sqlite3"))?;
    review_scoped(&root, &main, owner, link, mode, ids)
}
