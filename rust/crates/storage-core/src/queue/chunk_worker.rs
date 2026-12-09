//! Owned paid coverage checkpoint, atomic debt handoff and completed
//! chunk_results row. No file registration until ChunkAssembler succeeds.
use super::{
    chunk_recovery,
    chunk_source::emergency_source,
    debt::insert_debt,
    debt_scope,
    finalization::{view, Finalization},
    state::Queue,
};
use crate::Result;
use fuul_source_core::chapter_context::sha;
use rusqlite::{params, Connection};
use serde_json::{json, Value};

fn saved_payload(
    expected: &Finalization,
    checkpoint: &Value,
    deferred: bool,
    complete: bool,
) -> Result<Value> {
    let mut payload = debt_scope::checkpoint(expected.payload(), checkpoint)?;
    let value = &mut payload[8]["recovery_checkpoint"];
    value["deferred_recovery"] = json!(deferred);
    value["finalize_only"] = json!(deferred);
    value["_fuul_chunk_complete"] = json!(complete);
    Ok(payload)
}

fn fresh(expected: &Finalization) -> bool {
    let old = &expected.payload()[8];
    expected.payload()[0] == "epub_chunk"
        && expected.debts().is_empty()
        && (old.is_null() || old.is_object())
        && old["recovery_checkpoint"].is_null()
        && old["partial_translation"].is_null()
}

fn stable_source(expected: &Finalization, source: &str) -> Result<()> {
    if emergency_source(expected.payload())? != source {
        return Err("emergency source changed before queue commit".into());
    }
    Ok(())
}

impl Queue {
    /// Persist the exact paid source-scoped response before any local
    /// rendering or debt planning. RPD is owned by the executor.
    pub fn save_emergency_response(
        &self,
        expected: &Finalization,
        coverage: &Value,
    ) -> Result<bool> {
        if !fresh(expected) {
            return Err("invalid fresh emergency chunk".into());
        }
        let source = emergency_source(expected.payload())?;
        let chapter = expected.payload()[2]
            .as_str()
            .ok_or("missing chapter path")?;
        let checkpoint = json!({"mode":"coverage_v2","coverage":coverage,"source_hash":sha(&source),
            "root_request_id":Value::Null,"_fuul_applied_debts":[]});
        chunk_recovery::coverage(&source, chapter, &checkpoint)?;
        let payload = saved_payload(expected, &checkpoint, false, false)?;
        self.write(|tx| {
            if view(tx, expected.parent(), &expected.worker)?.as_ref() != Some(expected) {
                return Ok(false);
            }
            stable_source(expected, &source)?;
            tx.execute(
                "UPDATE tasks SET payload=? WHERE task_id=?",
                params![serde_json::to_string(&payload)?, expected.parent()],
            )?;
            Ok(true)
        })
    }

    /// Rebuild from the immutable original and owned checkpoint. No
    /// caller-supplied translated HTML is accepted at this boundary.
    pub fn settle_emergency(
        &self,
        expected: &Finalization,
        glossary: &[Value],
        now: f64,
    ) -> Result<Value> {
        if !now.is_finite() || expected.payload()[0] != "epub_chunk" {
            return Err("invalid emergency settlement".into());
        }
        let source = emergency_source(expected.payload())?;
        let result = chunk_recovery::settle(expected, &source, glossary)?;
        if !matches!(
            result["status"].as_str(),
            Some("CHUNK_COMPLETED" | "DEFERRED")
        ) {
            return Ok(result);
        }
        self.write(|tx| {
            if view(tx, expected.parent(), &expected.worker)?.as_ref() != Some(expected) {
                return Ok(json!({"status":"STALE_OWNER"}));
            }
            stable_source(expected, &source)?;
            commit(tx, expected, &result, now)
        })
    }
}

fn commit(conn: &Connection, expected: &Finalization, result: &Value, now: f64) -> Result<Value> {
    let complete = result["status"] == "CHUNK_COMPLETED";
    let payload = saved_payload(expected, &result["checkpoint"], !complete, complete)?;
    let status = if complete { "completed" } else { "held" };
    conn.execute(
        "UPDATE tasks SET payload=?,status=?,worker_id=NULL WHERE task_id=?",
        params![serde_json::to_string(&payload)?, status, expected.parent()],
    )?;
    if complete {
        let html = result["html"]
            .as_str()
            .filter(|s| !s.trim().is_empty())
            .ok_or("missing completed chunk XHTML")?;
        conn.execute("INSERT INTO chunk_results(task_id,translated_content,provider_id) VALUES (?,?,'gemini')",
            params![expected.parent(),html])?;
        Ok(json!({"status":"CHUNK_COMPLETED","task_id":expected.parent()}))
    } else {
        let jobs = result["jobs"]
            .as_array()
            .filter(|v| !v.is_empty())
            .ok_or("missing emergency debt jobs")?;
        for job in jobs {
            insert_debt(conn, expected.parent(), job, now)?;
        }
        Ok(json!({"status":"DEFERRED","debt_count":jobs.len()}))
    }
}
