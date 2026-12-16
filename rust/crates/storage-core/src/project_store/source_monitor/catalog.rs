//! Local catalog snapshot and append. Existing row IDs, titles and text stay unchanged.
use crate::{open_read_only, Result};
use rusqlite::{params, Connection, OpenFlags};
use serde_json::{json, Value};
use std::{fs, path::Path, time::Duration};

pub(super) fn open(root: &Path, writable: bool) -> Result<Connection> {
    let path = root.join("source_parser/china_projects.db");
    let meta = fs::symlink_metadata(&path)?;
    if !meta.is_file() || meta.file_type().is_symlink() || path.canonicalize()? != path {
        return Err("ordinary local monitor catalog required".into());
    }
    if !writable {
        return open_read_only(&path);
    }
    let conn = Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_WRITE)?;
    conn.busy_timeout(Duration::from_secs(5))?;
    conn.pragma_update(None, "foreign_keys", true)?;
    conn.pragma_update(None, "synchronous", "FULL")?;
    Ok(conn)
}

pub(super) fn snapshot(conn: &Connection, source: &Value) -> Result<Value> {
    use super::super::base::query;
    let book = source["source_book_id"].as_i64().ok_or("missing book ID")?;
    let url = source["source_url"].as_str().ok_or("missing source URL")?;
    let bindings = query(
        conn,
        "SELECT s.id,b.chapter_count FROM book_sources s JOIN books b ON b.id=s.book_id
         WHERE s.book_id=?1 AND s.book_url=?2",
        params![book, url],
    )?;
    if bindings.len() != 1 || bindings[0]["chapter_count"].as_i64().is_none() {
        return Err("local monitor book binding changed".into());
    }
    let rows = query(
        conn,
        "SELECT chapter_index AS 'index',chapter_title AS title,chapter_url AS url,source_url
         FROM book_toc_entries WHERE book_id=? ORDER BY chapter_index LIMIT 5001",
        [book],
    )?;
    if rows.len() > 5000
        || rows
            .iter()
            .enumerate()
            .any(|(i, row)| row["index"].as_u64() != Some(i as u64 + 1) || row["source_url"] != url)
    {
        return Err("local TOC incomplete or ambiguous; manual review required".into());
    }
    Ok(json!({"binding":bindings[0],"toc":rows}))
}

pub(super) fn append(conn: &Connection, source: &Value, target: &Value, old: usize) -> Result<()> {
    let book = source["source_book_id"].as_i64().ok_or("missing book ID")?;
    let url = source["source_url"].as_str().ok_or("missing source URL")?;
    let rows = target["toc"].as_array().ok_or("missing target TOC")?;
    for row in rows.iter().skip(old) {
        conn.execute(
            "INSERT INTO book_toc_entries(book_id,source_url,chapter_index,chapter_title,chapter_url)
             VALUES(?1,?2,?3,?4,?5)",
            params![
                book,
                url,
                row["index"].as_i64().ok_or("invalid index")?,
                row["title"].as_str().ok_or("missing title")?,
                row["url"].as_str().ok_or("missing chapter URL")?
            ],
        )?;
    }
    let count = target["binding"]["chapter_count"]
        .as_i64()
        .ok_or("missing count")?;
    conn.execute(
        "UPDATE books SET chapter_count=?1,updated_at=CURRENT_TIMESTAMP
         WHERE id=?2 AND chapter_count<?1",
        params![count, book],
    )?;
    if snapshot(conn, source)? != *target {
        return Err("monitor catalog readback mismatch".into());
    }
    Ok(())
}
