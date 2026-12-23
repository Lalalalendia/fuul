//! Scoped local QC, recomputed from a read-only snapshot. Never updates a cache.
mod consistency;
mod review;
pub use consistency::term_consistency;

use super::{super::base::one, card::scoped_project};
use crate::{open_read_only, Result};
use rusqlite::Connection;
use serde_json::{json, Value};
use std::path::Path;

const COUNTS: &str = "
    SELECT COUNT(*) AS chapters,
           COALESCE(SUM(CASE WHEN sc.translation_status IN ('translated','edited')
                             OR sc.translated_text_len>0 THEN 1 ELSE 0 END),0) AS translated_chapters,
           COALESCE(SUM(CASE WHEN sc.translation_revision_id>0 THEN 1 ELSE 0 END),0) AS aligned_chapters,
           COALESCE(SUM(CASE WHEN sc.translated_text_len>0 THEN 1 ELSE 0 END),0) AS review_chapters
    FROM project_sources ps JOIN source_chapters sc ON sc.project_source_id=ps.id
    WHERE ps.project_id=?";

fn counts(conn: &Connection, project: i64) -> Result<Value> {
    one(conn, COUNTS, [project])
}

pub fn summary(db: &Path, account: i64, project: i64) -> Result<Value> {
    let conn = open_read_only(db)?;
    let tx = conn.unchecked_transaction()?;
    scoped_project(&tx, account, project)?;
    let value = counts(&tx, project)?;
    tx.commit()?;
    Ok(value)
}

pub fn quick_review(db: &Path, account: i64, project: i64) -> Result<Value> {
    let conn = open_read_only(db)?;
    let tx = conn.unchecked_transaction()?;
    scoped_project(&tx, account, project)?;
    let count = counts(&tx, project)?["review_chapters"]
        .as_i64()
        .unwrap_or(0);
    let groups = review::read_groups(&tx, project)?;
    tx.commit()?;
    let (checked, findings) = review::inspect(groups)?;
    Ok(json!({
        "account_id":account,"project_id":project,"chapters":count,
        "checked":checked,"findings":findings,"mode":"quick","cache_written":false
    }))
}
