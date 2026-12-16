//! Read-only, exact binding of a due source and its local catalog.
use super::{
    base::query,
    workspace_exchange::{check_workspace, Scope},
};
use crate::{open_read_only, Result};
use fuul_source_core::chapter_context::sha;
use rusqlite::{params, Connection};
use serde_json::{json, Value};
use std::{fs, path::Path};

fn due_source(conn: &Connection, scope: Scope, now: &str) -> Result<Value> {
    let mut rows = query(
        conn,
        "SELECT ps.id,ps.project_id,ps.source_book_id,ps.source_url,ps.domain,
            ps.toc_count,ps.last_checked_at,ps.last_success_at,ps.next_check_at,
            ps.last_toc_hash,ps.consecutive_errors,ps.last_new_chapters
         FROM project_sources ps JOIN projects p ON p.id=ps.project_id
         WHERE p.account_id=?1 AND p.id=?2 AND ps.id=?3
         AND p.lifecycle_status='active' AND ps.auto_check=1
         AND ps.source_book_id>0 AND TRIM(ps.source_url)<>''
         AND (TRIM(ps.next_check_at)='' OR ps.next_check_at<=?4)
         AND NOT EXISTS (SELECT 1 FROM project_source_catalog_links l WHERE l.project_source_id=ps.id)",
        params![scope.account, scope.project, scope.source, now],
    )?;
    if rows.len() != 1 {
        return Err("source is not a due, active, local monitor binding".into());
    }
    Ok(rows.remove(0))
}

fn local_toc(root: &Path, source: &Value) -> Result<Vec<Value>> {
    let path = root.join("source_parser/china_projects.db");
    let meta = fs::symlink_metadata(&path)?;
    if !meta.is_file() || meta.file_type().is_symlink() || path.canonicalize()? != path {
        return Err("ordinary local monitor catalog required".into());
    }
    let conn = open_read_only(&path)?;
    let tx = conn.unchecked_transaction()?;
    let book = source["source_book_id"].as_i64().ok_or("missing book ID")?;
    let url = source["source_url"].as_str().ok_or("missing source URL")?;
    let bindings = query(
        &tx,
        "SELECT s.id FROM book_sources s JOIN books b ON b.id=s.book_id
         WHERE s.book_id=?1 AND s.book_url=?2",
        params![book, url],
    )?;
    if bindings.len() != 1 {
        return Err("local monitor book binding changed".into());
    }
    let rows = query(
        &tx,
        "SELECT chapter_index AS 'index',chapter_title AS title,chapter_url AS url,source_url
         FROM book_toc_entries WHERE book_id=? ORDER BY chapter_index LIMIT 5001",
        [book],
    )?;
    if rows.len() > 5000
        || source["toc_count"].as_u64() != Some(rows.len() as u64)
        || rows.iter().enumerate().any(|(i, row)| {
            row["index"].as_u64() != Some(i as u64 + 1) || row["source_url"] != url
        })
    {
        return Err("local TOC incomplete or ambiguous; manual review required".into());
    }
    tx.commit()?;
    Ok(rows)
}

/// No network, writes, credentials or profile paths are exposed.
pub fn review(root: &Path, scope: Scope, now: &str) -> Result<Value> {
    let root = check_workspace(root)?;
    let conn = open_read_only(&root.join("projects.sqlite3"))?;
    let tx = conn.unchecked_transaction()?;
    let source = due_source(&tx, scope, now)?;
    let toc = local_toc(&root, &source)?;
    tx.commit()?;
    let fingerprint = sha(&json!(["FUUL_SOURCE_MONITOR_V1", scope, source, toc]).to_string());
    Ok(json!({
        "scope":scope,"source":source,"toc":toc,
        "fingerprint":fingerprint,"remote_requests":0
    }))
}
