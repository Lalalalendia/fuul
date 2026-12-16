//! Read-only scoped snapshot of the exact source and its local catalog.
use super::catalog;
use crate::{
    monitor_journal, open_read_only,
    project_store::{
        base::query,
        workspace_exchange::{check_workspace, Scope},
    },
    Result,
};
use fuul_source_core::chapter_context::sha;
use rusqlite::{params, Connection};
use serde_json::{json, Value};
use std::path::Path;

pub(super) fn source_row(conn: &Connection, scope: Scope) -> Result<Value> {
    binding_row(conn, scope, true)
}

pub(super) fn binding_row(conn: &Connection, scope: Scope, enabled: bool) -> Result<Value> {
    let mut rows = query(
        conn,
        "SELECT ps.id,ps.project_id,ps.source_book_id,ps.source_url,ps.domain,
            ps.toc_count,ps.last_checked_at,ps.last_success_at,ps.next_check_at,
            ps.last_toc_hash,ps.consecutive_errors,ps.last_new_chapters,ps.last_check_error
         FROM project_sources ps JOIN projects p ON p.id=ps.project_id
         WHERE p.account_id=?1 AND p.id=?2 AND ps.id=?3
         AND p.lifecycle_status='active' AND ps.auto_check=?4
         AND ps.source_book_id>0 AND TRIM(ps.source_url)<>''
         AND NOT EXISTS (SELECT 1 FROM project_source_catalog_links l WHERE l.project_source_id=ps.id)
         AND NOT EXISTS (SELECT 1 FROM project_sources other
            WHERE other.source_book_id=ps.source_book_id AND other.id<>ps.id)",
        params![scope.account, scope.project, scope.source, i64::from(enabled)],
    )?;
    if rows.len() != 1 {
        return Err("source is not an active, unshared local monitor binding".into());
    }
    Ok(rows.remove(0))
}

pub(super) fn due(source: &Value, now: &str) -> Result<()> {
    let next = source["next_check_at"]
        .as_str()
        .ok_or("invalid monitor schedule")?;
    if now.is_empty() || (!next.trim().is_empty() && next > now) {
        return Err("source monitor is not due".into());
    }
    Ok(())
}

pub(super) fn fingerprint(scope: Scope, source: &Value, catalog: &Value) -> String {
    sha(&json!(["FUUL_SOURCE_MONITOR_V2", scope, source, catalog]).to_string())
}

pub(super) fn snapshot(conn: &Connection, root: &Path, scope: Scope, now: &str) -> Result<Value> {
    let source = source_row(conn, scope)?;
    due(&source, now)?;
    let catalog_conn = catalog::open(root, false)?;
    let tx = catalog_conn.unchecked_transaction()?;
    let catalog = catalog::snapshot(&tx, &source)?;
    tx.commit()?;
    let toc = &catalog["toc"];
    if source["toc_count"].as_u64() != toc.as_array().map(|rows| rows.len() as u64) {
        return Err("local TOC incomplete; manual review required".into());
    }
    Ok(json!({
        "scope":scope,"source":source,"toc":toc,"catalog":catalog,
        "fingerprint":fingerprint(scope,&source,&catalog),"remote_requests":0
    }))
}

/// No network, writes, credentials or profile paths are exposed.
pub fn review(root: &Path, scope: Scope, now: &str) -> Result<Value> {
    let root = check_workspace(root)?;
    monitor_journal::require_clear(&root)?;
    let conn = open_read_only(&root.join("projects.sqlite3"))?;
    let tx = conn.unchecked_transaction()?;
    let value = snapshot(&tx, &root, scope, now)?;
    tx.commit()?;
    monitor_journal::require_clear(&root)?;
    Ok(value)
}

/// The scheduler selects at most 50 due, supported, unshared bindings per tick.
/// No network or writes: exact catalog validation still precedes every probe.
pub fn due_scopes(root: &Path, now: &str, after: i64) -> Result<Vec<Scope>> {
    let root = check_workspace(root)?;
    monitor_journal::require_clear(&root)?;
    super::super::automation_queue::require_no_retained_batch(&root.join("projects.sqlite3"))?;
    let conn = open_read_only(&root.join("projects.sqlite3"))?;
    let rows = query(
        &conn,
        "SELECT p.account_id AS account,p.id AS project,ps.id AS source
         FROM project_sources ps JOIN projects p ON p.id=ps.project_id
         WHERE p.account_id>0 AND p.lifecycle_status='active'
         AND ps.auto_check=1 AND ps.source_book_id>0 AND TRIM(ps.source_url)<>''
         AND ps.domain IN ('69shuba.com','www.69shuba.com','101kanshu.com',
                           'www.101kanshu.com','101kks.com','www.101kks.com')
         AND (TRIM(ps.next_check_at)='' OR ps.next_check_at<=?1)
         AND NOT EXISTS (SELECT 1 FROM project_source_catalog_links l WHERE l.project_source_id=ps.id)
         AND NOT EXISTS (SELECT 1 FROM project_sources other
            WHERE other.source_book_id=ps.source_book_id AND other.id<>ps.id)
         ORDER BY CASE WHEN ps.id>?2 THEN 0 ELSE 1 END,ps.id LIMIT 50",
        params![now, after],
    )?;
    rows.into_iter()
        .map(|row| Ok(serde_json::from_value(row)?))
        .collect()
}
