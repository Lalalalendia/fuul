//! Session-scoped continuation of durable semantic repair candidates.
//! All local effects are guarded by exact queue ownership. No provider I/O.
use super::{
    finalization::{view, Finalization},
    state::Queue,
};
use crate::{
    epub_project::repair::{promote, RepairPublication},
    quality_store::{QualityStore, RepairVerification},
    Result,
};
use fuul_source_core::epub_batch::BatchGlossary;
use rusqlite::{params, Connection};
use serde_json::{json, Value};
use std::{collections::HashSet, path::Path};

pub struct RepairTaskReply<'a> {
    pub verification: &'a RepairVerification,
    pub raw: Option<&'a str>,
    pub error: Option<&'a str>,
    pub transient: bool,
    pub now: f64,
}

fn candidate_id(payload: &Value) -> Result<i64> {
    if payload[0] != "repair_verify_task" || payload.as_array().is_none_or(|a| a.len() != 2) {
        return Err("invalid repair verification task".into());
    }
    payload[1]
        .as_i64()
        .filter(|id| *id > 0)
        .ok_or_else(|| "invalid repair candidate ID".into())
}

fn active(conn: &Connection) -> Result<HashSet<i64>> {
    let mut stmt = conn.prepare(
        "SELECT payload FROM tasks WHERE task_type='repair_verify_task'
         AND status IN ('pending','in_progress')",
    )?;
    let rows = stmt.query_map([], |row| row.get::<_, String>(0))?;
    let mut ids = HashSet::new();
    for row in rows {
        let payload: Value = serde_json::from_str(&row?)?;
        ids.insert(candidate_id(&payload)?);
    }
    Ok(ids)
}

fn complete(conn: &Connection, expected: &Finalization) -> Result<()> {
    let count = conn.execute(
        "UPDATE tasks SET status='completed' WHERE task_id=? AND worker_id=? AND status='in_progress'",
        params![expected.parent(),expected.worker],
    )?;
    if count != 1 {
        return Err("repair task ownership lost".into());
    }
    Ok(())
}

fn requeue(conn: &Connection, expected: &Finalization) -> Result<()> {
    let count = conn.execute(
        "UPDATE tasks SET status='pending',worker_id=NULL,priority=1
         WHERE task_id=? AND worker_id=? AND status='in_progress'",
        params![expected.parent(), expected.worker],
    )?;
    if count != 1 {
        return Err("repair task ownership lost".into());
    }
    Ok(())
}

fn settle(
    conn: &Connection,
    expected: &Finalization,
    result: &Value,
    transient: bool,
) -> Result<&'static str> {
    match result["status"].as_str() {
        Some("VERIFIED_AWAITING_PROMOTION") => Ok("AWAITING_PROMOTION"),
        Some("REPAIR_REJECTED") => {
            complete(conn, expected)?;
            Ok("QUALITY_REJECTED")
        }
        Some("REPAIR_PENDING_VERIFY") if transient => {
            requeue(conn, expected)?;
            Ok("REQUEUED_NON_COUNTABLE")
        }
        Some("REPAIR_PENDING_VERIFY") => {
            complete(conn, expected)?;
            Ok("QUALITY_PENDING_VERIFY")
        }
        Some("STALE_CANDIDATE") => Ok("STALE_CANDIDATE"),
        _ => Err("unexpected durable verification result".into()),
    }
}

fn scope(conn: &Connection, expected: &Finalization) -> Result<Option<i64>> {
    if view(conn, expected.parent(), &expected.worker)?.as_ref() != Some(expected) {
        return Ok(None);
    }
    if !expected.debts().is_empty() {
        return Err("repair verification must not own translation debts".into());
    }
    Ok(Some(candidate_id(expected.payload())?))
}

impl Queue {
    /// Scan durable pending candidates when a project session starts.
    /// The caller must bind this queue to exactly one project. Active tasks
    /// deduplicate across restored sessions; completed tasks deduplicate only
    /// within their original session. Same-session ID survives snapshot.
    pub fn schedule_pending_repairs(&self, store: &QualityStore, session: &str) -> Result<usize> {
        if session.is_empty() || session.contains(':') {
            return Err("invalid repair session identity".into());
        }
        let ids = store.pending_repair_ids()?;
        self.write(|tx| {
            let mut active = active(tx)?;
            let sequence: f64 = tx.query_row("SELECT COALESCE(MAX(sequence),-1)+1 FROM tasks",[],|row|row.get(0))?;
            let mut inserted = 0;
            for id in ids {
                if !active.insert(id) {continue;}
                let task = format!("repair-verify:{session}:{id}");
                let payload = json!(["repair_verify_task",id]).to_string();
                inserted += tx.execute(
                    "INSERT OR IGNORE INTO tasks(task_id,payload,status,priority,sequence,task_type,estimated_request_cost)
                     VALUES (?,?,'pending',1,?,'repair_verify_task',1)",
                    params![task,payload,sequence+inserted as f64],
                )?;
            }
            Ok(inserted)
        })
    }

    /// The paid response is kept by the caller until this local transaction.
    /// Stale workers cannot update findings or settle a reassigned task.
    pub fn save_owned_repair_verdict(
        &self,
        expected: &Finalization,
        project: &Path,
        reply: RepairTaskReply<'_>,
    ) -> Result<Option<Value>> {
        self.write(|tx| {
            let Some(id) = scope(tx, expected)? else {
                return Ok(None);
            };
            if id != reply.verification.candidate_id() {
                return Err("repair verdict candidate mismatch".into());
            }
            let mut store = QualityStore::open(project)?;
            let result =
                store.save_repair_verdict(reply.verification, reply.raw, reply.error, reply.now)?;
            let status = settle(tx, expected, &result, reply.transient)?;
            Ok(Some(json!({"status":status,"result":result})))
        })
    }

    /// Resume already accepted proof after a file/queue crash gap, or install
    /// a newly verified candidate. Never complete before local file commit.
    pub fn publish_owned_repair(
        &self,
        expected: &Finalization,
        input: RepairPublication<'_>,
        context: &BatchGlossary<'_>,
    ) -> Result<Option<Value>> {
        self.write(|tx| {
            let Some(id) = scope(tx, expected)? else {
                return Ok(None);
            };
            if id != input.candidate_id {
                return Err("repair publication candidate mismatch".into());
            }
            let result = promote(input, context)?;
            complete(tx, expected)?;
            Ok(Some(result))
        })
    }

    pub fn complete_terminal_repair(
        &self,
        expected: &Finalization,
        project: &Path,
    ) -> Result<Option<Value>> {
        self.write(|tx| {
            let Some(id) = scope(tx, expected)? else {
                return Ok(None);
            };
            let store = QualityStore::open(project)?;
            let candidate = store
                .repair_candidate(id)?
                .ok_or("missing repair candidate")?;
            if !matches!(
                candidate["verification_status"].as_str(),
                Some("rejected" | "review_required")
            ) {
                return Err("candidate is not terminal without publication".into());
            }
            complete(tx, expected)?;
            Ok(Some(
                json!({"status":"QUALITY_ALREADY_TERMINAL","candidate_id":id,
                "verification_status":candidate["verification_status"]}),
            ))
        })
    }
}
