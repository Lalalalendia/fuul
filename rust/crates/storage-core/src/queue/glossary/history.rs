//! Canonical history is the original SQLite glossary_results table.
use super::super::{finalization::Finalization, state::Queue};
use super::ownership::{complete, owned};
use crate::Result;
use fuul_source_core::{glossary_batch::decode_reply, glossary_discovery::validate_canonization};
use rusqlite::{params, Connection};
use serde_json::{json, Value};
use std::collections::HashSet;

pub struct CanonizationReply<'a> {
    pub raw: &'a str,
    pub partial: bool,
    pub network_partial: bool,
    pub force: bool,
    pub now: f64,
}

pub(super) fn mode(mode: &str) -> Result<()> {
    if matches!(mode, "supplement" | "update" | "accumulate") {
        Ok(())
    } else {
        Err("unknown glossary merge mode".into())
    }
}

pub(super) fn rows(conn: &Connection, mode_name: &str, raw: bool) -> Result<Vec<Value>> {
    mode(mode_name)?;
    let sql = if raw && mode_name == "accumulate" {
        "SELECT original,rus,note,timestamp FROM glossary_results ORDER BY timestamp ASC,id ASC"
            .to_owned()
    } else {
        let direction = if mode_name == "supplement" {
            "ASC"
        } else {
            "DESC"
        };
        format!("WITH RankedTerms AS (
            SELECT id,original,rus,note,timestamp,ROW_NUMBER() OVER (
            PARTITION BY LOWER(TRIM(original)) ORDER BY timestamp {direction},id {direction}) rn
            FROM glossary_results)
            SELECT original,rus,note,timestamp FROM RankedTerms WHERE rn=1 ORDER BY timestamp ASC,id ASC")
    };
    let mut stmt = conn.prepare(&sql)?;
    let mut cursor = stmt.query([])?;
    let mut result = Vec::new();
    while let Some(row) = cursor.next()? {
        result.push(
            json!({"original":row.get::<_,String>(0)?,"rus":row.get::<_,Option<String>>(1)?,
            "note":row.get::<_,Option<String>>(2)?,"timestamp":row.get::<_,f64>(3)?}),
        );
    }
    Ok(result)
}

fn prior(conn: &Connection, key: &str, task: &str, term: &Value) -> Result<(bool, bool)> {
    let existing: bool = conn.query_row(
        "SELECT EXISTS(SELECT 1 FROM glossary_results WHERE LOWER(TRIM(original))=?)",
        [key],
        |row| row.get(0),
    )?;
    let duplicate: bool = conn.query_row(
        "SELECT EXISTS(SELECT 1 FROM glossary_results WHERE LOWER(TRIM(original))=? AND task_id=? AND rus=? AND note=?)",
        params![key,task,term["rus"].as_str(),term["note"].as_str()],|row|row.get(0),
    )?;
    Ok((existing, duplicate))
}

fn save(conn: &Connection, expected: &Finalization, terms: &[Value], now: f64) -> Result<Value> {
    let mut new = HashSet::new();
    let mut updated = HashSet::new();
    let mut insert = Vec::new();
    let task = expected.parent();
    let chapters = expected.payload()[2]
        .as_array()
        .ok_or("missing canonization chapters")?;
    let chapters_json = serde_json::to_string(chapters)?;
    for term in terms {
        let original = term["original"]
            .as_str()
            .ok_or("missing canonical original")?;
        let key = original.trim().to_lowercase();
        let (existing, duplicate) = prior(conn, &key, task, term)?;
        if existing {
            updated.insert(key);
        } else {
            new.insert(key);
        }
        if !duplicate {
            insert.push(term);
        }
    }
    for term in insert {
        conn.execute(
            "INSERT INTO glossary_results(task_id,timestamp,chapters_json,original,rus,note) VALUES (?,?,?,?,?,?)",
            params![task,now,chapters_json,term["original"].as_str(),term["rus"].as_str(),term["note"].as_str()],
        )?;
    }
    Ok(json!({"new":new.len(),"updated":updated.len(),"total":terms.len()}))
}

impl Queue {
    pub fn glossary_rows(&self, mode: &str, raw: bool) -> Result<Vec<Value>> {
        self.read(|conn| rows(conn, mode, raw))
    }

    pub fn settle_glossary_canonization(
        &self,
        expected: &Finalization,
        reply: CanonizationReply<'_>,
    ) -> Result<Option<Value>> {
        if !reply.now.is_finite() {
            return Err("invalid glossary timestamp".into());
        }
        self.write(|tx| {
            if !owned(tx,expected,"canonization")? {
                return Ok(None);
            }
            let candidates = expected.payload()[3]["candidates"].as_array().ok_or("missing canonization candidates")?;
            let (payload, partial) = decode_reply(reply.raw,reply.partial,reply.network_partial)?;
            let (terms,rejected) = validate_canonization(&payload,candidates,reply.force);
            let stats = save(tx,expected,&terms,reply.now)?;
            complete(tx,expected)?;
            Ok(Some(json!({"status":"GLOSSARY_CANONIZATION_SETTLED","stats":stats,"terms":terms,
                "rejected":rejected,"partial":partial || expected.payload()[3]["discovery_partial"]==true})))
        })
    }
}
