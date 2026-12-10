//! Owned queue transitions. The caller supplies stable task IDs and validated
//! JSON payloads; no provider request is made by this storage layer.
use super::{
    emergency,
    finalization::{view, Finalization},
    fresh_retry,
    schema::task_type,
    state::{Claim, Queue, Requeue},
};
use crate::Result;
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Map, Value};

fn checked_payload(payload: &Value) -> Result<String> {
    if !payload.is_array() || task_type(payload) == "unknown" {
        return Err("invalid queue payload".into());
    }
    Ok(serde_json::to_string(payload)?)
}

fn owned(conn: &Connection, id: &str, worker: &str) -> Result<bool> {
    Ok(conn.query_row(
        "SELECT EXISTS(SELECT 1 FROM tasks WHERE task_id=? AND worker_id=? AND status='in_progress')",
        params![id, worker],
        |row| row.get(0),
    )?)
}

fn failure(conn: &Connection, id: &str, error: Option<&str>, now: f64) -> Result<()> {
    if let Some(error) = error {
        if !now.is_finite() {
            return Err("invalid error timestamp".into());
        }
        conn.execute(
            "INSERT INTO task_errors(task_id,error_type,timestamp) VALUES (?,?,?)",
            params![id, error, now],
        )?;
    }
    Ok(())
}

impl Queue {
    /// Append without replacing existing work or overwriting completed IDs.
    /// Priority and sequence are explicit, as in the Python queue schema.
    pub fn add(&self, id: &str, payload: &Value, priority: i64, sequence: f64) -> Result<bool> {
        let data = checked_payload(payload)?;
        if id.is_empty() || !sequence.is_finite() {
            return Err("invalid queue identity or sequence".into());
        }
        self.write(|tx| {
            Ok(tx.execute(
                "INSERT OR IGNORE INTO tasks(task_id,payload,status,priority,sequence,task_type)
                 VALUES (?,?,'pending',?,?,?)",
                params![id, data, priority, sequence, task_type(payload)],
            )? == 1)
        })
    }

    pub fn set_cost(&self, id: &str, cost: i64) -> Result<bool> {
        self.write(|tx| {
            Ok(tx.execute(
                "UPDATE tasks SET estimated_request_cost=? WHERE task_id=?",
                params![cost.max(1), id],
            )? == 1)
        })
    }

    pub fn claim(&self, worker: &str) -> Result<Option<Claim>> {
        if worker.is_empty() {
            return Err("empty worker identity".into());
        }
        self.write(|tx| claim_next(tx, worker))
    }

    /// Managed workers own at most one active task/debt group.
    pub fn claim_worker_task(&self, worker: &str) -> Result<Option<Claim>> {
        if worker.is_empty() {
            return Err("empty worker identity".into());
        }
        self.write(|tx| {
            if has_active(tx, worker)? {
                return Err("worker still owns unfinished work".into());
            }
            claim_next(tx, worker)
        })
    }

    /// Reject a late result after rescue/reassignment. Chunk output and
    /// completion commit together; a failed write leaves the task owned.
    pub fn complete(&self, id: &str, worker: &str, chunk: Option<(&str, &str)>) -> Result<bool> {
        self.write(|tx| {
            if !owned(tx, id, worker)? {
                return Ok(false);
            }
            if let Some((text, provider)) = chunk {
                tx.execute(
                    "INSERT OR REPLACE INTO chunk_results(task_id,translated_content,provider_id)
                     VALUES (?,?,?)",
                    params![id, text, provider],
                )?;
            }
            tx.execute("UPDATE tasks SET status='completed' WHERE task_id=?", [id])?;
            Ok(true)
        })
    }

    pub fn fail(&self, id: &str, worker: &str, error: Option<&str>, now: f64) -> Result<bool> {
        self.write(|tx| {
            if !owned(tx, id, worker)? {
                return Ok(false);
            }
            failure(tx, id, error, now)?;
            tx.execute("UPDATE tasks SET status='failed' WHERE task_id=?", [id])?;
            Ok(true)
        })
    }

    /// Atomic failure history + retry transition. Original Python preserves
    /// an epub_batch payload on retry, even when supplied a replacement.
    pub fn requeue(
        &self,
        id: &str,
        worker: &str,
        mode: Requeue,
        replacement: Option<&Value>,
        error: Option<&str>,
        now: f64,
    ) -> Result<bool> {
        self.write(|tx| {
            if !owned(tx, id, worker)? {
                return Ok(false);
            }
            failure(tx, id, error, now)?;
            match mode {
                Requeue::Front => front(tx, id)?,
                Requeue::Retry => retry(tx, id, replacement)?,
            }
            Ok(true)
        })
    }

    /// Rescue the worker's tasks and in-flight debt jobs, preserving their
    /// payloads, results and failure history.
    pub fn rescue(&self, worker: &str, now: f64) -> Result<(usize, usize)> {
        if !now.is_finite() {
            return Err("invalid recovery timestamp".into());
        }
        self.write(|tx| rescue_owned(tx, worker, now))
    }

    pub fn history(&self, id: &str) -> Result<Value> {
        self.read(|conn| read_history(conn, id))
    }
}

fn claim_next(conn: &Connection, worker: &str) -> Result<Option<Claim>> {
    let next = conn
        .query_row(
            "SELECT task_id,payload,estimated_request_cost FROM tasks WHERE status='pending'
         ORDER BY priority DESC,sequence ASC LIMIT 1",
            [],
            |row| {
                Ok((
                    row.get::<_, String>(0)?,
                    row.get::<_, String>(1)?,
                    row.get::<_, i64>(2)?,
                ))
            },
        )
        .optional()?;
    let Some((task_id, data, cost)) = next else {
        return Ok(None);
    };
    let payload = serde_json::from_str(&data)?;
    let changed = conn.execute(
        "UPDATE tasks SET status='in_progress',worker_id=? WHERE task_id=? AND status='pending'",
        params![worker, task_id],
    )?;
    if changed != 1 {
        return Err("queue claim lost".into());
    }
    Ok(Some(Claim {
        task_id,
        payload,
        request_cost: cost.max(1),
    }))
}

fn has_active(conn: &Connection, worker: &str) -> Result<bool> {
    Ok(conn.query_row(
        "SELECT EXISTS(SELECT 1 FROM tasks WHERE worker_id=?1 AND status='in_progress')
         OR EXISTS(SELECT 1 FROM translation_debts WHERE worker_id=?1 AND status='in_progress')",
        [worker],
        |row| row.get(0),
    )?)
}

fn rescue_owned(conn: &Connection, worker: &str, now: f64) -> Result<(usize, usize)> {
    let tasks = conn.execute(
        "UPDATE tasks SET status='pending',priority=0,worker_id=NULL,
         sequence=(SELECT COALESCE(MIN(sequence),0)-1 FROM tasks)
         WHERE worker_id=? AND status='in_progress'",
        [worker],
    )?;
    let debts = conn.execute(
        "UPDATE translation_debts SET status='pending',worker_id=NULL,updated_at=?
         WHERE worker_id=? AND status='in_progress'",
        params![now, worker],
    )?;
    Ok((tasks, debts))
}

fn read_history(conn: &Connection, id: &str) -> Result<Value> {
    let mut stmt = conn.prepare(
        "SELECT error_type,COUNT(*) FROM task_errors WHERE task_id=? GROUP BY error_type",
    )?;
    let mut rows = stmt.query([id])?;
    let mut errors = Map::new();
    let mut total = 0_i64;
    while let Some(row) = rows.next()? {
        let name: String = row.get(0)?;
        let count: i64 = row.get(1)?;
        total += count;
        errors.insert(name, json!(count));
    }
    Ok(json!({"errors":errors,"total_count":total}))
}

fn front(conn: &Connection, id: &str) -> Result<()> {
    conn.execute(
        "UPDATE tasks SET status='pending',worker_id=NULL,priority=0,
         sequence=(SELECT COALESCE(MIN(sequence),0)-1 FROM tasks) WHERE task_id=?",
        [id],
    )?;
    Ok(())
}

fn retry(conn: &Connection, id: &str, replacement: Option<&Value>) -> Result<()> {
    if let Some(payload) = replacement.filter(|p| task_type(p) != "epub_batch") {
        let data = checked_payload(payload)?;
        conn.execute(
            "UPDATE tasks SET payload=?,task_type=? WHERE task_id=?",
            params![data, task_type(payload), id],
        )?;
    }
    conn.execute(
        "UPDATE tasks SET status='pending',worker_id=NULL,priority=1 WHERE task_id=?",
        [id],
    )?;
    Ok(())
}

/// Coherent snapshot used by worker policy. One unique worker generation
/// must process each claim serially.
#[derive(PartialEq)]
pub struct FailureClaim {
    owned: Finalization,
    history: Value,
}

impl FailureClaim {
    pub fn payload(&self) -> &Value {
        self.owned.payload()
    }
    pub fn history(&self) -> &Value {
        &self.history
    }
    pub fn task_id(&self) -> &str {
        self.owned.parent()
    }
}

pub enum FailureAction<'a> {
    RetryCountable,
    RetryNonCountable,
    Fail,
    StopWorker,
    Fresh { budget_ok: bool, reason: &'a str },
    Emergency { ids: &'a [String] },
}

fn failure_claim(conn: &Connection, id: &str, worker: &str) -> Result<Option<FailureClaim>> {
    let Some(owned) = view(conn, id, worker)? else {
        return Ok(None);
    };
    Ok(Some(FailureClaim {
        owned,
        history: read_history(conn, id)?,
    }))
}

fn has_checkpoint(payload: &Value) -> bool {
    let index = match task_type(payload) {
        "epub" | "epub_batch" => 3,
        "epub_chunk" => 8,
        _ => return false,
    };
    payload[index]["recovery_checkpoint"].is_object()
}

fn terminal_failure(conn: &Connection, claim: &FailureClaim) -> Result<Value> {
    if claim
        .owned
        .debts()
        .iter()
        .any(|debt| matches!(debt["status"].as_str(), Some("pending" | "in_progress")))
    {
        return Err("active recovery debt must be settled before terminal failure".into());
    }
    conn.execute(
        "UPDATE tasks SET status='failed' WHERE task_id=?",
        [claim.task_id()],
    )?;
    Ok(json!({"status":"PERMANENT_FAILURE"}))
}

fn apply_failure(
    conn: &Connection,
    claim: &FailureClaim,
    action: FailureAction<'_>,
    error: Option<&str>,
    now: f64,
) -> Result<Value> {
    let id = claim.task_id();
    // Insert the counted error exactly once with the selected transition.
    failure(conn, id, error, now)?;
    match action {
        FailureAction::RetryCountable => {
            retry(conn, id, None)?;
            Ok(json!({"status":"REQUEUED_COUNTABLE"}))
        }
        FailureAction::RetryNonCountable => {
            if has_checkpoint(claim.payload()) {
                retry(conn, id, None)?;
            } else {
                front(conn, id)?;
            }
            Ok(json!({"status":"REQUEUED_NON_COUNTABLE"}))
        }
        FailureAction::Fail => terminal_failure(conn, claim),
        FailureAction::StopWorker => {
            let (tasks, debts) = rescue_owned(conn, &claim.owned.worker, now)?;
            Ok(json!({"status":"WORKER_STOPPED","rescued_tasks":tasks,"rescued_debts":debts}))
        }
        FailureAction::Fresh { budget_ok, reason } => {
            let result =
                fresh_retry::apply(conn, id, claim.payload(), budget_ok, reason, None, now)?;
            if result["allowed"] == true {
                Ok(json!({"status":"REQUEUED_FRESH_ONCE","fresh":result}))
            } else {
                terminal_failure(conn, claim).map(|mut failed| {
                    failed["fresh"] = result;
                    failed
                })
            }
        }
        FailureAction::Emergency { ids } => {
            emergency::apply(conn, &claim.owned, ids, now)?;
            Ok(json!({"status":"EMERGENCY_SPLIT","children":ids.len()}))
        }
    }
}

impl Queue {
    pub fn worker_failure_claim(&self, id: &str, worker: &str) -> Result<Option<FailureClaim>> {
        self.read(|conn| failure_claim(conn, id, worker))
    }

    /// Compare ownership, exact payload/debts and failure history before
    /// any write. No arbitrary exception checkpoint is installed here.
    pub fn settle_worker_failure(
        &self,
        expected: &FailureClaim,
        action: FailureAction<'_>,
        recorded: Option<&str>,
        now: f64,
    ) -> Result<Option<Value>> {
        if !now.is_finite() {
            return Err("invalid worker failure timestamp".into());
        }
        self.write(|tx| {
            if failure_claim(tx, expected.task_id(), &expected.owned.worker)?.as_ref()
                != Some(expected)
            {
                return Ok(None);
            }
            apply_failure(tx, expected, action, recorded, now).map(Some)
        })
    }
}
