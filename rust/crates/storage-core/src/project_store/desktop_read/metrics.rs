//! Scoped advertising and statistics views; no remote requests or mutation.
mod ads;
mod statistics;

use super::card::scoped_project;
use crate::{open_read_only, Result};
use serde_json::{json, Value};
use std::path::Path;

pub fn snapshot(db: &Path, account: i64, project: i64) -> Result<Value> {
    let conn = open_read_only(db)?;
    let tx = conn.unchecked_transaction()?;
    let summary = scoped_project(&tx, account, project)?;
    let advertising = ads::summary(&tx, account, project)?;
    let statistics = statistics::snapshot(&tx, project)?;
    let value = json!({
        "project_id": project, "account_id": account,
        "title_ru": summary["title_ru"],
        "rulate_book_id": advertising["rulate_book_id"],
        "advertising": advertising, "statistics": statistics,
    });
    tx.commit()?;
    Ok(value)
}
