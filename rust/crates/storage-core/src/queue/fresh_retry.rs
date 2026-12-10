//! Single full EPUB retry after terminal deferred recovery, with an atomic
//! ownership, active debt, checkpoint, marker and history transaction.
use super::state::Queue;
use crate::Result;
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Value};

fn fresh_payload(payload: &Value, reason: &str) -> Option<Value> {
    let mut values = payload.as_array()?.clone();
    if values.first()?.as_str()? != "epub" {
        return None;
    }
    let metadata = values.get(3)?.as_object()?;
    let checkpoint = metadata.get("recovery_checkpoint")?;
    if metadata.get("fresh_retry_used") == Some(&json!(true))
        || checkpoint["_fuul_primary_complete"] == true
        || checkpoint["deferred_recovery"] != true
        || checkpoint["finalize_only"] != true
    {
        return None;
    }
    let mut metadata = metadata.clone();
    metadata.remove("recovery_checkpoint");
    metadata.remove("partial_translation");
    metadata.insert("fresh_retry_used".into(), json!(true));
    metadata.insert(
        "fresh_retry_origin".into(),
        json!(if reason.is_empty() {
            "terminal_targeted_recovery"
        } else {
            reason
        }),
    );
    values.truncate(4);
    values[3] = Value::Object(metadata);
    Some(json!(values))
}

fn denied(reason: &str, active: i64) -> Value {
    json!({"allowed":false,"deleted":0,"active":active,"reason":reason})
}

pub(super) fn apply(
    conn: &Connection,
    parent: &str,
    payload: &Value,
    budget_ok: bool,
    reason: &str,
    recorded_error: Option<&str>,
    now: f64,
) -> Result<Value> {
    if !budget_ok {
        return Ok(denied("budget", 0));
    }
    let Some(fresh) = fresh_payload(payload, reason) else {
        return Ok(denied("checkpoint_or_marker", 0));
    };
    let active: i64 = conn.query_row(
        "SELECT COUNT(*) FROM translation_debts WHERE parent_task_id=?
         AND status IN ('pending','in_progress')",
        [parent],
        |row| row.get(0),
    )?;
    if active > 0 {
        return Ok(denied("active_debt", active));
    }
    let deleted = conn.execute(
        "DELETE FROM translation_debts WHERE parent_task_id=?",
        [parent],
    )?;
    if let Some(error) = recorded_error {
        conn.execute(
            "INSERT INTO task_errors(task_id,error_type,timestamp) VALUES (?,?,?)",
            params![parent, error, now],
        )?;
    }
    conn.execute(
        "UPDATE tasks SET payload=?,status='pending',worker_id=NULL,priority=1 WHERE task_id=?",
        params![serde_json::to_string(&fresh)?, parent],
    )?;
    Ok(json!({"allowed":true,"deleted":deleted,"active":0,"payload":fresh}))
}

impl Queue {
    /// Only call after worker policy approves RETRY_FRESH_ONCE and verifies
    /// remaining request runway. Actual provider starts still pass RPD.
    pub fn fresh_retry(
        &self,
        parent: &str,
        worker: &str,
        budget_ok: bool,
        reason: &str,
        recorded_error: Option<&str>,
        now: f64,
    ) -> Result<Value> {
        if !now.is_finite() {
            return Err("invalid fresh retry timestamp".into());
        }
        if !budget_ok {
            return Ok(denied("budget", 0));
        }
        self.write(|tx| {
            let payload: Option<String> = tx.query_row(
                "SELECT payload FROM tasks WHERE task_id=? AND worker_id=? AND status='in_progress'",
                params![parent, worker],
                |row| row.get(0),
            ).optional()?;
            let Some(payload) = payload else {
                return Ok(denied("owner", 0));
            };
            apply(tx,parent,&serde_json::from_str(&payload)?,budget_ok,reason,recorded_error,now)
        })
    }
}

#[cfg(test)]
mod tests;
