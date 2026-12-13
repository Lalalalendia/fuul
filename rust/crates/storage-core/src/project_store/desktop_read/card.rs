//! Scoped, query-only project card metadata. Chapter bodies never cross this boundary.
use super::super::{
    base::{clean, one, query},
    normalize_source_url, source_url_identity,
};
use crate::{open_read_only, Result};
use rusqlite::{params, Connection};
use serde_json::{json, Value};
use std::{collections::BTreeSet, path::Path};

const SUMMARY: &str = "
    SELECT p.id,p.account_id,p.title_ru,p.rulate_url,p.rulate_chapter_count,
           p.cover_url,p.lifecycle_status,
           COALESCE(a.login,'') AS account_login,
           COALESCE(a.site_user_id,0) AS account_site_user_id
    FROM projects p LEFT JOIN rulate_accounts a ON a.id=p.account_id
    WHERE p.id=?1 AND p.account_id=?2";
const RULATE: &str = "
    SELECT id,project_id,toc_order,rulate_chapter_id,chapter_number,chapter_title,chapter_url,
           is_paid,is_delayed,scheduled_at,scheduled_text,chapter_status,text_len,sync_status,
           last_error,fetched_at,updated_at
    FROM rulate_chapters WHERE project_id=? ORDER BY toc_order ASC,id ASC";
const SOURCES: &str = "
    SELECT id,project_id,source_book_id,source_url,domain,external_book_id,toc_count,is_primary,
           auto_check,last_new_chapters,last_checked_at,last_check_error
    FROM project_sources WHERE project_id=?
    ORDER BY toc_count DESC,is_primary DESC,id ASC";
const SOURCE_TOC: &str = "
    SELECT id,project_source_id,chapter_index,chapter_title,chapter_url,text_len,
           normalized_text_len,normalization_status,normalized_at,parse_status,parse_error,
           edited_text_len,edited_at,
           CASE WHEN edited_at<>'' THEN edited_text_len
                WHEN normalized_text_len>0 THEN normalized_text_len ELSE text_len END AS working_text_len,
           translated_text_len,translation_status,translation_error,translation_quality_status,
           translation_revision_id,translated_at,publish_status,publish_error,
           rulate_chapter_id,published_at,updated_at
    FROM source_chapters WHERE project_source_id=? ORDER BY chapter_index ASC";
const LINKS: &str = "
    SELECT l.project_id,l.project_source_id,l.source_chapter_index,l.rulate_chapter_id,
           COALESCE(r.toc_order,0) AS rulate_toc_order,
           COALESCE(r.chapter_title,'') AS rulate_chapter_title
    FROM source_rulate_links l LEFT JOIN rulate_chapters r
      ON r.project_id=l.project_id AND r.rulate_chapter_id=l.rulate_chapter_id
    WHERE l.project_id=?1 AND l.project_source_id=?2
    ORDER BY l.source_chapter_index ASC,r.toc_order ASC,l.rulate_chapter_id ASC";

pub(super) fn scoped_project(conn: &Connection, account: i64, project: i64) -> Result<Value> {
    if account < 0 || project <= 0 {
        return Err("invalid project scope".into());
    }
    let row = one(conn, SUMMARY, params![project, account])?;
    if row.is_null() {
        return Err("project outside account scope".into());
    }
    Ok(row)
}

fn sources(conn: &Connection, project: i64) -> Result<Vec<Value>> {
    let mut known = BTreeSet::new();
    let mut result = Vec::new();
    for row in query(conn, SOURCES, [project])? {
        let url = row["source_url"].as_str().unwrap_or("");
        let identity = source_url_identity(url)?;
        if known.insert(if identity.is_empty() {
            clean(url).to_owned()
        } else {
            identity
        }) {
            result.push(row);
        }
    }
    let found = one(
        conn,
        "SELECT source_url,source_domain FROM rulate_source_discovery
         WHERE project_id=? AND scan_status='found' AND TRIM(source_url)<>''
         ORDER BY scanned_at DESC,id DESC LIMIT 1",
        [project],
    )?;
    if !found.is_null() {
        let url = normalize_source_url(found["source_url"].as_str().unwrap_or(""))?;
        let identity = source_url_identity(&url)?;
        if !url.is_empty() && !known.contains(&identity) {
            result.push(json!({
                "id": 0, "project_id": project, "source_book_id": 0,
                "source_url": url, "domain": found["source_domain"].as_str().unwrap_or(""),
                "external_book_id": "", "toc_count": 0, "is_primary": 1, "discovered_only": 1
            }));
        }
    }
    Ok(result)
}

/// One consistent read transaction. No browser settings, prompts, or chapter bodies.
pub fn project_card(db: &Path, account: i64, project: i64) -> Result<Value> {
    let conn = open_read_only(db)?;
    let tx = conn.unchecked_transaction()?;
    let summary = scoped_project(&tx, account, project)?;
    let sources = sources(&tx, project)?;
    let rulate = query(&tx, RULATE, [project])?;
    let sync = one(
        &tx,
        "SELECT COUNT(*) AS total,
                COALESCE(SUM(CASE WHEN sync_status='synced' AND text_len>0 THEN 1 ELSE 0 END),0) AS synced,
                COALESCE(SUM(CASE WHEN sync_status='error' THEN 1 ELSE 0 END),0) AS failed
         FROM rulate_chapters WHERE project_id=?",
        [project],
    )?;
    let glossary_mirror = query(
        &tx,
        "SELECT original,rus,note,updated_at FROM project_glossary
         WHERE project_id=? ORDER BY original COLLATE NOCASE ASC,original ASC",
        [project],
    )?;
    tx.commit()?;
    Ok(json!({
        "summary": summary, "sources": sources, "rulate": rulate,
        "sync": sync, "glossary_mirror": glossary_mirror
    }))
}

/// Original JSON has priority for viewing; no automatic mirror repair.
pub fn project_card_with_glossary(db: &Path, account: i64, project: i64) -> Result<Value> {
    let mut value = project_card(db, account, project)?;
    let mirror = value["glossary_mirror"]
        .as_array()
        .ok_or("invalid glossary mirror")?;
    let glossary = super::super::glossary_ops::card_snapshot(db, project, mirror);
    value["glossary"] = glossary;
    Ok(value)
}

/// Persisted chapter states only. The external catalog TOC must still be merged
/// by the caller; sparse local prepared-translation sources use these rows directly.
pub fn source_card(db: &Path, account: i64, project: i64, source: i64) -> Result<Value> {
    let conn = open_read_only(db)?;
    let tx = conn.unchecked_transaction()?;
    scoped_project(&tx, account, project)?;
    if source <= 0
        || one(
            &tx,
            "SELECT id FROM project_sources WHERE id=?1 AND project_id=?2",
            params![source, project],
        )?
        .is_null()
    {
        return Err("source outside project scope".into());
    }
    let chapters = query(&tx, SOURCE_TOC, [source])?;
    let links = query(&tx, LINKS, params![project, source])?;
    tx.commit()?;
    Ok(json!({"chapters": chapters, "links": links}))
}
