//! Idempotent legacy catalog registration using the existing database schema.
use crate::{project_store::base::query, Result};
use rusqlite::{params, Connection, OpenFlags, TransactionBehavior};
use serde_json::Value;
use std::{path::Path, time::Duration};

pub(super) fn ensure(path: &Path, identity: &Value, project: i64, title: &str) -> Result<i64> {
    if !path.is_file() {
        return Err("existing China catalog required to save snapshot-only Boosty preview".into());
    }
    let external = identity["external_book_id"]
        .as_str()
        .ok_or("missing file identity")?;
    let url = identity["source_url"].as_str().ok_or("missing file URL")?;
    let mut conn = Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_WRITE)?;
    conn.busy_timeout(Duration::from_secs(5))?;
    conn.pragma_update(None, "foreign_keys", true)?;
    let tx = conn.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let rows = query(
        &tx,
        "SELECT b.id FROM books b JOIN book_sources s ON s.book_id=b.id
        WHERE s.domain='file' AND s.external_book_id=?",
        [external],
    )?;
    let book = match rows.as_slice() {
        [row] => row["id"].as_i64().ok_or("invalid catalog book ID")?,
        [] => {
            tx.execute(
                "INSERT INTO books(cn_title,ru_title,notes) VALUES(?,?,?)",
                params![
                    format!("Импортированные переводы проекта #{project}"),
                    title,
                    "Локальный источник готовых переводов без оригинальных текстов"
                ],
            )?;
            let id = tx.last_insert_rowid();
            tx.execute("INSERT INTO book_sources(book_id,domain,book_url,external_book_id,chapter_count,is_primary,last_scan_status)
                VALUES(?,'file',?,?,0,0,'ok')",params![id,url,external])?;
            id
        }
        _ => return Err("ambiguous imported-translation catalog identity".into()),
    };
    tx.commit()?;
    Ok(book)
}
