//! Journal both endpoints, validate them before mutation, replay only exact endpoints.
use super::{
    catalog,
    intent::{checked, retry_time, rows, Intent},
    review::{snapshot, source_row},
};
use crate::{
    monitor_journal,
    project_store::{base::ProjectStore, workspace_exchange::Scope},
    Result,
};
use rusqlite::{params, Connection, TransactionBehavior};
use serde_json::Value;
use std::path::Path;

fn endpoint(current: &Value, before: &Value, target: &Value) -> Result<bool> {
    if current == target {
        Ok(true)
    } else if current == before {
        Ok(false)
    } else {
        Err("monitor recovery endpoint changed independently".into())
    }
}

fn project_update(conn: &Connection, scope: Scope, source: &Value) -> Result<()> {
    let text = |key| {
        source[key]
            .as_str()
            .ok_or("invalid monitor timestamp or hash")
    };
    let number = |key| source[key].as_i64().ok_or("invalid monitor count");
    if conn.execute(
        "UPDATE project_sources SET toc_count=?1,last_checked_at=?2,last_success_at=?2,
         next_check_at=?3,last_toc_hash=?4,last_new_chapters=?5,consecutive_errors=0,
         last_check_error='',updated_at=CURRENT_TIMESTAMP WHERE id=?6",
        params![
            number("toc_count")?,
            text("last_checked_at")?,
            text("next_check_at")?,
            text("last_toc_hash")?,
            number("last_new_chapters")?,
            scope.source
        ],
    )? != 1
        || source_row(conn, scope)? != *source
    {
        return Err("monitor project readback mismatch".into());
    }
    Ok(())
}

pub(super) fn apply(store: &mut ProjectStore, root: &Path, intent: &Intent) -> Result<()> {
    let target = intent.endpoints()?;
    let mut catalog_conn = catalog::open(root, true)?;
    store.conn.pragma_update(None, "synchronous", "FULL")?;
    let project_tx = store
        .conn
        .transaction_with_behavior(TransactionBehavior::Immediate)?;
    let catalog_tx = catalog_conn.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let old_source = &intent.before["source"];
    let old_catalog = &intent.before["catalog"];
    let project_done = endpoint(
        &source_row(&project_tx, intent.scope)?,
        old_source,
        &target.source,
    )?;
    let catalog_done = endpoint(
        &catalog::snapshot(&catalog_tx, old_source)?,
        old_catalog,
        &target.catalog,
    )?;
    // Both endpoints must be recognized before changing either database.
    if !catalog_done {
        catalog::append(
            &catalog_tx,
            old_source,
            &target.catalog,
            rows(&old_catalog["toc"])?.len(),
        )?;
    }
    catalog_tx.commit()?;
    if !project_done {
        project_update(&project_tx, intent.scope, &target.source)?;
    }
    project_tx.commit()?;
    monitor_journal::finish(root)
}

pub(super) fn recover(store: &mut ProjectStore, root: &Path) -> Result<()> {
    if let Some(intent) = monitor_journal::read::<Intent>(root)? {
        apply(store, root, &intent)?;
    }
    Ok(())
}

pub(in crate::project_store) fn save(
    store: &mut ProjectStore,
    root: &Path,
    scope: Scope,
    before: &Value,
    remote: Vec<Value>,
    now: i64,
    hours: i64,
) -> Result<Value> {
    monitor_journal::require_clear(root)?;
    if snapshot(&store.conn, root, scope, &checked(now)?)? != *before {
        return Err("monitor review changed before save".into());
    }
    let intent = Intent::new(scope, before.clone(), remote, now, hours);
    let target = intent.endpoints()?;
    monitor_journal::write(root, &intent)?;
    apply(store, root, &intent)?;
    Ok(target.source)
}

pub(in crate::project_store) fn save_failure(
    store: &mut ProjectStore,
    root: &Path,
    scope: Scope,
    before: &Value,
    now: i64,
    error: &str,
) -> Result<Value> {
    monitor_journal::require_clear(root)?;
    let checked = checked(now)?;
    if snapshot(&store.conn, root, scope, &checked)? != *before {
        return Err("monitor review changed before recording failure".into());
    }
    let count = before["source"]["consecutive_errors"]
        .as_i64()
        .unwrap_or(0)
        .max(0)
        .saturating_add(1);
    let next = retry_time(count, now)?;
    store.conn.pragma_update(None, "synchronous", "FULL")?;
    store.source_check_failure(scope.source, error, &checked, &next, count)?;
    source_row(&store.conn, scope)
}
