//! A local catalog revision includes the exact link identity and the last sync time.
use super::{erolate_actions::write_catalog, erolate_schema as schema, erolate_view as view};
use crate::{open_read_only, project_store::workspace_exchange::check_workspace, Result};
use fuul_source_core::chapter_context::sha;
use rusqlite::{params, Connection, TransactionBehavior};
use serde_json::{json, Value};
use std::path::Path;

use super::erolate_request::CatalogBook;

fn state(conn: &Connection, owner: i64, link: i64) -> Result<Value> {
    if !schema::ready(conn)? {
        return Err("Erolate migration requires initialization".into());
    }
    let binding = view::link(conn, owner, link)?;
    let books = view::books(conn, link)?;
    let revision = view::catalog_revision(link, &books);
    let fingerprint = sha(&json!(["FUUL_EROLATE_SYNC_V1", owner, binding, revision]).to_string());
    Ok(json!({
        "link":binding,"books":books,"catalog_revision":revision,"fingerprint":fingerprint
    }))
}

pub fn sync_review(root: &Path, owner: i64, link: i64) -> Result<Value> {
    let root = check_workspace(root)?;
    let projects = open_read_only(&root.join("projects.sqlite3"))?;
    view::account(&projects, owner)?;
    let ledger = schema::read(&root)?.ok_or("initialize Erolate ledger first")?;
    let tx = ledger.unchecked_transaction()?;
    let result = state(&tx, owner, link)?;
    tx.commit()?;
    Ok(result)
}

fn settle_in(
    conn: &Connection,
    owner: i64,
    link: i64,
    expected: &str,
    rows: &[CatalogBook],
    complete: bool,
) -> Result<Value> {
    if state(conn, owner, link)?["fingerprint"] != expected {
        return Err("Erolate catalog changed during browser review".into());
    }
    write_catalog(conn, link, rows, complete)?;
    if complete {
        conn.execute(
            "UPDATE erolate_links SET last_sync_at=CURRENT_TIMESTAMP
             WHERE id=?1 AND rulate_account_id=?2",
            params![link, owner],
        )?;
    }
    Ok(json!({
        "status":if complete {"CATALOG_SYNCED"} else {"CATALOG_MERGED"},
        "count":rows.len(),"complete":complete
    }))
}

pub(in crate::project_store) fn settle(
    root: &Path,
    projects: &Connection,
    owner: i64,
    link: i64,
    expected: &str,
    rows: &[CatalogBook],
    complete: bool,
) -> Result<Value> {
    view::account(projects, owner)?;
    let mut conn = schema::writable(root, false)?;
    let tx = conn.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let result = settle_in(&tx, owner, link, expected, rows, complete)?;
    tx.commit()?;
    Ok(result)
}

#[cfg(test)]
#[path = "erolate_sync_state/tests.rs"]
mod tests;
