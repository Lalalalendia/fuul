//! Single-chapter read boundary. Whole-book metadata requests never carry bodies.
use super::{super::base::one, card::scoped_project};
use crate::{open_read_only, Result};
use rusqlite::{params, Connection};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::path::Path;

const MAX_BYTES: i64 = 2 * 1024 * 1024;

const SOURCE: &str = "
    SELECT sc.project_source_id,sc.chapter_index,sc.chapter_title,sc.chapter_url,
           sc.source_text,sc.normalized_source_text,sc.edited_source_text,
           sc.edited_at,sc.normalization_status,sc.parse_status,sc.translation_status,
           sc.translated_text_len,sc.translation_revision_id,sc.updated_at
    FROM source_chapters sc JOIN project_sources ps ON ps.id=sc.project_source_id
    WHERE ps.project_id=?1 AND ps.id=?2 AND sc.chapter_index=?3
      AND LENGTH(CAST(COALESCE(sc.source_text,'') AS BLOB))+
          LENGTH(CAST(COALESCE(sc.normalized_source_text,'') AS BLOB))+
          LENGTH(CAST(COALESCE(sc.edited_source_text,'') AS BLOB))<=?4";

fn identity(source: i64, chapter: i64) -> Result<()> {
    if source <= 0 || chapter <= 0 {
        return Err("invalid chapter identity".into());
    }
    Ok(())
}

pub(crate) fn source_row(
    conn: &Connection,
    account: i64,
    project: i64,
    source: i64,
    chapter: i64,
) -> Result<Value> {
    identity(source, chapter)?;
    scoped_project(conn, account, project)?;
    let row = one(conn, SOURCE, params![project, source, chapter, MAX_BYTES])?;
    if row.is_null() || !matches!(row["parse_status"].as_str(), Some("saved" | "fuul_toc")) {
        return Err("saved source chapter unavailable or oversized".into());
    }
    Ok(row)
}

pub(crate) fn revision(row: &Value) -> Result<String> {
    Ok(format!("{:x}", Sha256::digest(serde_json::to_vec(row)?)))
}

pub fn source_snapshot(
    db: &Path,
    account: i64,
    project: i64,
    source: i64,
    chapter: i64,
) -> Result<Value> {
    let conn = open_read_only(db)?;
    let tx = conn.unchecked_transaction()?;
    let row = source_row(&tx, account, project, source, chapter)?;
    let token = revision(&row)?;
    tx.commit()?;
    Ok(json!({
        "kind":"source","account_id":account,"project_id":project,
        "chapter":row,"revision":token
    }))
}

pub fn rulate_snapshot(db: &Path, account: i64, project: i64, chapter: i64) -> Result<Value> {
    if chapter <= 0 {
        return Err("invalid chapter identity".into());
    }
    let conn = open_read_only(db)?;
    let tx = conn.unchecked_transaction()?;
    scoped_project(&tx, account, project)?;
    let row = one(
        &tx,
        "SELECT rulate_chapter_id,chapter_title,chapter_html,fetched_at,sync_status
         FROM rulate_chapters WHERE project_id=?1 AND rulate_chapter_id=?2
         AND text_len>0 AND LENGTH(CAST(chapter_html AS BLOB))<=?3",
        params![project, chapter, MAX_BYTES],
    )?;
    if row["chapter_html"]
        .as_str()
        .is_none_or(|s| s.trim().is_empty())
    {
        return Err("local Rulate chapter unavailable or oversized".into());
    }
    tx.commit()?;
    Ok(json!({"kind":"rulate","account_id":account,"project_id":project,"chapter":row}))
}

/// A revision also covers the source bodies and translation provenance, so an
/// editor cannot silently replace a concurrent source or translation change.
pub(crate) fn translation_row(
    conn: &Connection,
    account: i64,
    project: i64,
    source: i64,
    chapter: i64,
) -> Result<Value> {
    identity(source, chapter)?;
    scoped_project(conn, account, project)?;
    let row = one(
        conn,
        "SELECT sc.id,sc.project_source_id,sc.chapter_index,sc.chapter_title,sc.chapter_url,
                sc.translated_html,sc.translated_text,sc.translated_text_len,
                sc.translation_status,sc.translation_error,sc.translation_source_hash,
                sc.translation_qc_json,sc.translation_quality_json,sc.translation_quality_status,
                sc.translation_revision_id,sc.translation_edited_at,sc.translated_at,
                sc.source_text,sc.normalized_source_text,sc.edited_source_text,
                sc.edited_at,sc.normalized_at,sc.updated_at,
                sc.rulate_chapter_id,sc.publish_status,sc.published_at
         FROM source_chapters sc JOIN project_sources ps ON ps.id=sc.project_source_id
         WHERE ps.project_id=?1 AND ps.id=?2 AND sc.chapter_index=?3
           AND LENGTH(CAST(COALESCE(sc.source_text,'') AS BLOB))+
               LENGTH(CAST(COALESCE(sc.normalized_source_text,'') AS BLOB))+
               LENGTH(CAST(COALESCE(sc.edited_source_text,'') AS BLOB))+
               LENGTH(CAST(COALESCE(sc.translated_html,'') AS BLOB))+
               LENGTH(CAST(COALESCE(sc.translated_text,'') AS BLOB))+
               LENGTH(CAST(COALESCE(sc.translation_qc_json,'') AS BLOB))+
               LENGTH(CAST(COALESCE(sc.translation_quality_json,'') AS BLOB))<=?4",
        params![project, source, chapter, MAX_BYTES],
    )?;
    if row.is_null() {
        return Err("translation chapter unavailable or oversized".into());
    }
    Ok(row)
}

pub fn translation_snapshot(
    db: &Path,
    account: i64,
    project: i64,
    source: i64,
    chapter: i64,
) -> Result<Value> {
    let conn = open_read_only(db)?;
    let tx = conn.unchecked_transaction()?;
    let mut row = translation_row(&tx, account, project, source, chapter)?;
    let token = revision(&row)?;
    let visible = row.as_object_mut().ok_or("invalid chapter row")?;
    for field in [
        "source_text",
        "normalized_source_text",
        "edited_source_text",
        "translation_quality_json",
        "translation_source_hash",
    ] {
        visible.remove(field);
    }
    tx.commit()?;
    Ok(json!({
        "kind":"translation","account_id":account,"project_id":project,
        "chapter":row,"revision":token
    }))
}
