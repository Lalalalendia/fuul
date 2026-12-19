//! Account-scoped local views. Read-only inspection never creates a ledger.
use super::erolate_schema as schema;
use crate::{
    open_read_only,
    project_store::{
        base::{one, query},
        workspace_exchange::check_workspace,
    },
    Result,
};
use fuul_source_core::chapter_context::sha;
use rusqlite::{params, Connection};
use serde_json::{json, Value};
use std::path::Path;

pub(super) fn account(conn: &Connection, owner: i64) -> Result<()> {
    if owner <= 0 || one(conn, "SELECT id FROM rulate_accounts WHERE id=?", [owner])?.is_null() {
        return Err("unknown Rulate account".into());
    }
    Ok(())
}

pub(super) fn link(conn: &Connection, owner: i64, id: i64) -> Result<Value> {
    let row = one(
        conn,
        "SELECT * FROM erolate_links WHERE id=?1 AND rulate_account_id=?2",
        params![id, owner],
    )?;
    if id <= 0 || row.is_null() {
        return Err("Erolate link outside selected Rulate account".into());
    }
    Ok(row)
}

pub(super) fn bounded(rows: Vec<Value>) -> Result<Vec<Value>> {
    if rows.len() > 5000 {
        return Err("Erolate local view exceeds 5000 rows; manual review required".into());
    }
    Ok(rows)
}

pub(super) fn books(conn: &Connection, id: i64) -> Result<Vec<Value>> {
    bounded(query(
        conn,
        "SELECT book_id,title,active,excluded FROM erolate_books
         WHERE link_id=? ORDER BY book_id LIMIT 5001",
        [id],
    )?)
}

pub(super) fn catalog_revision(id: i64, rows: &[Value]) -> String {
    sha(&json!(["FUUL_EROLATE_LOCAL_CATALOG_V1", id, rows]).to_string())
}

fn selected(conn: &Connection, owner: i64, id: i64) -> Result<Value> {
    let link = link(conn, owner, id)?;
    let books = books(conn, id)?;
    let matches = bounded(query(
        conn,
        "SELECT m.project_id,m.book_id,m.origin,m.matched_at,b.title,b.active,b.excluded
         FROM erolate_matches m LEFT JOIN erolate_books b
         ON b.link_id=m.link_id AND b.book_id=m.book_id
         WHERE m.link_id=? ORDER BY m.project_id LIMIT 5001",
        [id],
    )?)?;
    let receipts = query(
        conn,
        "SELECT status,COUNT(*) AS count FROM erolate_ad_log WHERE link_id=?
         GROUP BY status ORDER BY status",
        [id],
    )?;
    Ok(json!({
        "link":link,"catalog_revision":catalog_revision(id,&books),
        "books":books,"matches":matches,"receipt_counts":receipts
    }))
}

pub fn status(root: &Path, owner: i64, id: Option<i64>) -> Result<Value> {
    let root = check_workspace(root)?;
    let projects = open_read_only(&root.join("projects.sqlite3"))?;
    account(&projects, owner)?;
    let local_projects = bounded(query(
        &projects,
        "SELECT id,title_ru,rulate_book_id,lifecycle_status FROM projects
         WHERE account_id=? ORDER BY id LIMIT 5001",
        [owner],
    )?)?;
    let legacy_present = schema::has_legacy(&projects)?;
    let ledger = schema::read(&root)?;
    let mut value = json!({
        "account":owner,"state":"initialize_required","legacy_present":legacy_present,
        "sidecar_present":ledger.is_some(),"projects":local_projects,
        "links":[],"selected":null,"remote_requests":0
    });
    if let Some(conn) = ledger {
        let tx = conn.unchecked_transaction()?;
        if schema::ready(&tx)? {
            let links = bounded(query(
                &tx,
                "SELECT * FROM erolate_links WHERE rulate_account_id=? ORDER BY erolate_user_id LIMIT 5001",
                [owner],
            )?)?;
            value["state"] = json!("ready");
            value["links"] = json!(links);
            if let Some(id) = id {
                value["selected"] = selected(&tx, owner, id)?;
            }
        }
        tx.commit()?;
    }
    Ok(value)
}
