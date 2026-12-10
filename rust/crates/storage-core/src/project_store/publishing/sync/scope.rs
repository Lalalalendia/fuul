//! Immutable account, book and local TOC identity for read-only collection.
use crate::{
    project_store::base::{one, query, ProjectStore},
    Result,
};
use fuul_source_core::chapter_context::sha;
use rusqlite::Connection;
use serde_json::Value;

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct SyncScope {
    pub project: i64,
    pub account: i64,
    pub site_user: i64,
    pub book: i64,
    pub(super) before: String,
}

fn load(conn: &Connection, project: i64, account: i64) -> Result<SyncScope> {
    let row = one(
        conn,
        "SELECT p.rulate_book_id,p.account_id,a.site_user_id FROM projects p
        JOIN rulate_accounts a ON p.account_id=a.id WHERE p.id=?",
        [project],
    )?;
    let book = row["rulate_book_id"].as_i64().unwrap_or(0);
    let site_user = row["site_user_id"].as_i64().unwrap_or(0);
    if project <= 0 || account <= 0 || book <= 0 || site_user <= 0 || row["account_id"] != account {
        return Err("invalid sync account/book binding".into());
    }
    let entries=query(conn,"SELECT rulate_chapter_id,toc_order,chapter_title,chapter_url,is_paid,is_delayed,
        scheduled_at,scheduled_text,chapter_status FROM rulate_chapters WHERE project_id=? ORDER BY rulate_chapter_id",[project])?;
    let before = sha(&serde_json::to_string(&entries)?);
    Ok(SyncScope {
        project,
        account,
        site_user,
        book,
        before,
    })
}

pub(super) fn current(conn: &Connection, scope: &SyncScope) -> Result<()> {
    if load(conn, scope.project, scope.account)? != *scope {
        return Err("sync account/book or local TOC changed".into());
    }
    Ok(())
}

pub(super) fn entries(snapshot: &Value) -> Result<&Vec<Value>> {
    snapshot["chapters"]
        .as_array()
        .ok_or("missing normalized chapters".into())
}

impl ProjectStore {
    pub fn sync_scope(&self, project: i64, account: i64) -> Result<SyncScope> {
        load(&self.conn, project, account)
    }
}
