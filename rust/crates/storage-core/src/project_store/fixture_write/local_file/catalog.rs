//! Idempotent local catalog admission. Do not edit any existing catalog book.
use super::plan::Plan;
use crate::Result;
use rusqlite::{params, Connection, OpenFlags, TransactionBehavior};
use std::{path::Path, time::Duration};

fn existing(conn: &Connection, plan: &Plan) -> Result<Option<i64>> {
    let mut statement = conn.prepare(
        "SELECT book_id,book_url,external_book_id,chapter_count FROM book_sources
         WHERE domain='file' AND (book_url=?1 OR external_book_id=?2)",
    )?;
    let rows = statement
        .query_map(params![plan.url, plan.external], |r| {
            Ok((
                r.get::<_, i64>(0)?,
                r.get::<_, String>(1)?,
                r.get::<_, String>(2)?,
                r.get::<_, i64>(3)?,
            ))
        })?
        .collect::<std::result::Result<Vec<_>, _>>()?;
    match rows.as_slice() {
        [] => Ok(None),
        [(book, url, external, count)]
            if url == &plan.url
                && external == &plan.external
                && *count == i64::try_from(plan.chapters.len())? =>
        {
            Ok(Some(*book))
        }
        _ => Err("catalog source exists with different identity or count".into()),
    }
}

fn verify_toc(conn: &Connection, book: i64, plan: &Plan) -> Result<()> {
    let mut statement = conn.prepare(
        "SELECT chapter_index,chapter_title,chapter_url FROM book_toc_entries
         WHERE book_id=?1 AND source_url=?2 ORDER BY chapter_index",
    )?;
    let rows = statement
        .query_map(params![book, plan.url], |r| {
            Ok((
                r.get::<_, i64>(0)?,
                r.get::<_, String>(1)?,
                r.get::<_, String>(2)?,
            ))
        })?
        .collect::<std::result::Result<Vec<_>, _>>()?;
    if rows.len() != plan.chapters.len()
        || rows
            .iter()
            .zip(&plan.chapters)
            .any(|((index, title, url), chapter)| {
                *index != chapter.index || title != &chapter.title || url != &chapter.url
            })
    {
        return Err("catalog table of contents differs; existing data preserved".into());
    }
    Ok(())
}

pub(super) fn ensure(path: &Path, plan: &Plan) -> Result<i64> {
    let mut conn = Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_WRITE)?;
    conn.busy_timeout(Duration::from_secs(5))?;
    conn.pragma_update(None, "foreign_keys", true)?;
    let tx = conn.transaction_with_behavior(TransactionBehavior::Immediate)?;
    if let Some(book) = existing(&tx, plan)? {
        verify_toc(&tx, book, plan)?;
        tx.commit()?;
        return Ok(book);
    }
    let count = i64::try_from(plan.chapters.len())?;
    tx.execute(
        "INSERT INTO books(cn_title,chapter_count,notes) VALUES(?,?,'FUUL local file import')",
        params![plan.title, count],
    )?;
    let book = tx.last_insert_rowid();
    tx.execute(
        "INSERT INTO book_sources(book_id,domain,book_url,external_book_id,chapter_count,
         is_primary,last_scan_status) VALUES(?,'file',?,?,?,1,'ok')",
        params![book, plan.url, plan.external, count],
    )?;
    for chapter in &plan.chapters {
        tx.execute(
            "INSERT INTO book_toc_entries(book_id,source_url,chapter_index,chapter_title,chapter_url)
             VALUES(?,?,?,?,?)",
            params![book, plan.url, chapter.index, chapter.title, chapter.url],
        )?;
    }
    tx.commit()?;
    Ok(book)
}
