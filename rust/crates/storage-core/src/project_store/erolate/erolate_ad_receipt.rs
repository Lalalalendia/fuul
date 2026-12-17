//! Durable review receipt and exact fragment read-back evidence in one SQLite transaction.
use super::erolate_schema as schema;
use crate::{project_store::base::one, Result};
use rusqlite::{params, Connection};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::path::Path;

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Proof {
    pub owner: i64,
    pub site_user: i64,
    pub book: i64,
    pub link: i64,
    pub project: i64,
    pub chapter: i64,
    pub task: Value,
    pub action: String,
    pub after: Vec<String>,
}

const DDL: &str = "
    CREATE TABLE IF NOT EXISTS erolate_native_ad_intents(
        project_id INTEGER NOT NULL,
        chapter_id INTEGER NOT NULL,
        payload TEXT NOT NULL,
        PRIMARY KEY(project_id, chapter_id)
    );";

fn hash(s: &str) -> bool {
    s.len() == 64
        && s.bytes()
            .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
}

pub(super) fn validate(proof: &Proof) -> Result<()> {
    let digest = proof.task["html_hash"]
        .as_str()
        .ok_or("missing notice digest")?;
    if proof.after.is_empty()
        || proof.after.len() > 512
        || !proof.after.iter().all(|s| hash(s))
        || !hash(digest)
        || proof.after.iter().filter(|s| s.as_str() == digest).count() != 1
        || !matches!(proof.action.as_str(), "create" | "replace" | "unchanged")
    {
        return Err("invalid fragment read-back evidence".into());
    }
    Ok(())
}

pub(super) fn begin(conn: &Connection, proof: &Proof) -> Result<()> {
    validate(proof)?;
    conn.execute_batch(DDL)?;
    let raw = serde_json::to_string(proof)?;
    conn.execute(
        "INSERT INTO erolate_native_ad_intents(project_id,chapter_id,payload) VALUES(?,?,?)",
        params![proof.project, proof.chapter, raw],
    )?;
    let book = proof.task["erolate_book_id"]
        .as_i64()
        .ok_or("missing Erolate book")?;
    let digest = proof.task["html_hash"]
        .as_str()
        .ok_or("missing notice digest")?;
    if conn.execute(
        "INSERT INTO erolate_ad_log(link_id,project_id,rulate_chapter_id,erolate_book_id,
             html_hash,status,action,last_error,advertised_book_ids)
         VALUES(?,?,?,?,?,'review',?,'Remote write not confirmed',?)
         ON CONFLICT(link_id,project_id,rulate_chapter_id) DO UPDATE SET
             erolate_book_id=excluded.erolate_book_id,html_hash=excluded.html_hash,
             status='review',action=excluded.action,last_error=excluded.last_error,
             advertised_book_ids=excluded.advertised_book_ids,updated_at=CURRENT_TIMESTAMP
         WHERE erolate_ad_log.status<>'review'",
        params![
            proof.link,
            proof.project,
            proof.chapter,
            book,
            digest,
            proof.action,
            proof.task["advertised_book_ids"].to_string()
        ],
    )? != 1
    {
        return Err("retained Erolate review receipt blocks another write".into());
    }
    Ok(())
}

pub(super) fn load(conn: &Connection, project: i64, chapter: i64) -> Result<Proof> {
    let row = one(
        conn,
        "SELECT payload FROM erolate_native_ad_intents WHERE project_id=? AND chapter_id=?",
        params![project, chapter],
    )?;
    let raw = row["payload"]
        .as_str()
        .ok_or("no native Erolate write intent")?;
    if raw.len() > 256 * 1024 {
        return Err("oversized Erolate write intent".into());
    }
    let proof: Proof = serde_json::from_str(raw)?;
    validate(&proof)?;
    if proof.project != project || proof.chapter != chapter {
        return Err("Erolate intent identity mismatch".into());
    }
    Ok(proof)
}

pub(super) fn finish(conn: &Connection, proof: &Proof, after: &[String]) -> Result<()> {
    if after != proof.after.as_slice() || &load(conn, proof.project, proof.chapter)? != proof {
        return Err("Erolate fragment proof differs; retain review receipt".into());
    }
    if conn.execute(
        "UPDATE erolate_ad_log SET status='done',last_error='',updated_at=CURRENT_TIMESTAMP
         WHERE link_id=?1 AND project_id=?2 AND rulate_chapter_id=?3 AND status='review'
         AND erolate_book_id=?4 AND html_hash=?5 AND action=?6 AND advertised_book_ids=?7",
        params![
            proof.link,
            proof.project,
            proof.chapter,
            proof.task["erolate_book_id"].as_i64(),
            proof.task["html_hash"].as_str(),
            proof.action,
            proof.task["advertised_book_ids"].to_string()
        ],
    )? != 1
    {
        return Err("retained Erolate receipt changed".into());
    }
    if conn.execute(
        "DELETE FROM erolate_native_ad_intents WHERE project_id=? AND chapter_id=?",
        params![proof.project, proof.chapter],
    )? != 1
    {
        return Err("missing Erolate write intent".into());
    }
    Ok(())
}

/// Independent reader; no handle to the active write transaction is exposed.
pub(in crate::project_store) fn committed_intent(
    root: &Path,
    link: i64,
    project: i64,
    chapter: i64,
) -> Result<()> {
    let conn = schema::read(root)?.ok_or("missing Erolate ledger")?;
    let count: i64 = conn.query_row(
        "SELECT COUNT(*) FROM erolate_native_ad_intents i
         JOIN erolate_ad_log a ON a.project_id=i.project_id
         AND a.rulate_chapter_id=i.chapter_id
         WHERE a.link_id=?1 AND i.project_id=?2 AND i.chapter_id=?3 AND a.status='review'",
        params![link, project, chapter],
        |r| r.get(0),
    )?;
    if count != 1 {
        return Err("recorded editor observed no committed intent".into());
    }
    Ok(())
}

#[cfg(test)]
#[path = "erolate_ad_receipt/tests.rs"]
mod tests;
