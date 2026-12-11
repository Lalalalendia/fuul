//! Metadata-only inventory with book-wide reservation semantics.
mod model;
mod queries;

use self::model::Inventory;
use crate::{
    project_store::base::{one, ProjectStore},
    Result,
};
use rusqlite::Connection;
use serde_json::{json, Value};
use std::collections::BTreeMap;

fn load(conn: &Connection, project: Option<i64>) -> Result<BTreeMap<i64, Inventory>> {
    let mut map = BTreeMap::<i64, Inventory>::new();
    for row in queries::ready(conn, project)? {
        let pid = row["project_id"].as_i64().ok_or("invalid project ID")?;
        if let Some(index) = row["chapter_index"].as_i64().filter(|i| *i > 0) {
            map.entry(pid).or_default().ready.insert(index);
        }
    }
    for row in queries::local(conn, project)? {
        let pid = row["project_id"].as_i64().ok_or("invalid project ID")?;
        map.entry(pid).or_default().local(&row)?;
    }
    for row in queries::external(conn, project)? {
        let pid = row["project_id"].as_i64().ok_or("invalid project ID")?;
        map.entry(pid).or_default().external(&row)?;
    }
    Ok(map)
}

impl ProjectStore {
    /// Quick list: never loads chapter bodies or source chapter rows.
    pub fn boosty_book_summaries(&self, rulate_account: Option<i64>) -> Result<Vec<Value>> {
        queries::summaries(&self.conn, rulate_account)
    }

    /// The account filter limits displayed posts, not book-wide reservations.
    pub fn boosty_book_detail(&self, project: i64, account: Option<i64>) -> Result<Value> {
        let tx = self.conn.unchecked_transaction()?;
        let detail = self.detail_in_snapshot(project, account)?;
        tx.commit()?;
        Ok(detail)
    }

    pub(super) fn detail_in_snapshot(&self, project: i64, account: Option<i64>) -> Result<Value> {
        if one(&self.conn, "SELECT id FROM projects WHERE id=?", [project])?.is_null() {
            return Err("unknown Boosty book".into());
        }
        if let Some(id) = account {
            if one(
                &self.conn,
                "SELECT id FROM boosty_accounts WHERE id=?",
                [id],
            )?
            .is_null()
            {
                return Err("unknown Boosty account".into());
            }
        }
        let inventory = load(&self.conn, Some(project))?
            .remove(&project)
            .unwrap_or_default();
        let mut detail = inventory.detail(project);
        detail["post_rows"] = json!(self.boosty_post_headers(project, account)?);
        detail["external_rows"] = json!(self.boosty_external_posts(project, account)?);
        Ok(detail)
    }

    /// Fixed query count, independent of book count.
    pub fn boosty_book_overviews(&self) -> Result<Vec<Value>> {
        let tx = self.conn.unchecked_transaction()?;
        let books = queries::summaries(&tx, None)?;
        let mut inventories = load(&tx, None)?;
        let result = books
            .iter()
            .map(|book| {
                let pid = book["project_id"].as_i64().ok_or("invalid project ID")?;
                Ok(inventories
                    .remove(&pid)
                    .unwrap_or_default()
                    .overview(book, pid))
            })
            .collect::<Result<Vec<_>>>()?;
        tx.commit()?;
        Ok(result)
    }
}

#[cfg(test)]
mod tests;
