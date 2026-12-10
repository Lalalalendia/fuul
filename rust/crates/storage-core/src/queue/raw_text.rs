//! Owned direct-text results live in the existing task payload snapshot.
use super::{
    finalization::{view, Finalization},
    state::Queue,
};
use crate::Result;
use fuul_source_core::chapter_context::sha;
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Value};

const KEY: &str = "fuul_raw_text_scope_v1";

fn original(payload: &Value) -> Result<Value> {
    let values = payload.as_array().ok_or("invalid raw task")?;
    if !(3..=4).contains(&values.len())
        || payload[0] != "raw_text_translation"
        || !payload[1].as_str().is_some_and(|s| !s.trim().is_empty())
        || !payload[2].is_string()
    {
        return Err("invalid raw translation source or prompt".into());
    }
    Ok(json!(&values[..3]))
}

fn result(payload: &Value) -> Result<&Value> {
    let row = &payload[3];
    let input = original(payload)?;
    let html = row["html"]
        .as_str()
        .filter(|s| !s.is_empty())
        .ok_or("missing raw result")?;
    let partial = row["partial"]
        .as_bool()
        .ok_or("missing raw result disposition")?;
    if row["source_scope"] != sha(&input.to_string())
        || row["result_hash"] != sha(&json!([html, partial]).to_string())
    {
        return Err("raw result scope mismatch".into());
    }
    Ok(row)
}

fn scope(conn: &Connection, settings: &str, bound: bool) -> Result<String> {
    let mut stmt =
        conn.prepare("SELECT task_id,payload,status FROM tasks ORDER BY sequence,task_id")?;
    let mut rows = stmt.query([])?;
    let mut inputs = Vec::new();
    while let Some(row) = rows.next()? {
        let id: String = row.get(0)?;
        let payload: Value = serde_json::from_str(&row.get::<_, String>(1)?)?;
        let status: String = row.get(2)?;
        let input = original(&payload)?;
        if status == "completed" && bound {
            result(&payload)?;
        } else if payload.as_array().is_none_or(|v| v.len() != 3) || (!bound && status != "pending")
        {
            return Err("mixed or unbound started raw session".into());
        }
        inputs.push(json!([id, input]));
    }
    if inputs.is_empty() {
        return Err("empty raw session".into());
    }
    Ok(sha(&json!([settings, inputs]).to_string()))
}

impl Queue {
    /// Bind the whole original task set, not just a sampled file signature.
    pub fn bind_raw_text_session(&self, settings: &str) -> Result<()> {
        if settings.is_empty() {
            return Err("missing raw session settings".into());
        }
        self.write(|tx| {
            let debts: bool =
                tx.query_row("SELECT EXISTS(SELECT 1 FROM translation_debts)", [], |r| {
                    r.get(0)
                })?;
            if debts {
                return Err("raw session cannot contain translation debts".into());
            }
            tx.execute_batch(
                "CREATE TABLE IF NOT EXISTS meta_info (key TEXT PRIMARY KEY,value TEXT)",
            )?;
            let saved: Option<String> = tx
                .query_row("SELECT value FROM meta_info WHERE key=?", [KEY], |r| {
                    r.get(0)
                })
                .optional()?;
            let actual = scope(tx, settings, saved.is_some())?;
            if let Some(saved) = saved {
                if saved != actual {
                    return Err("raw session source or settings changed".into());
                }
            } else {
                tx.execute(
                    "INSERT INTO meta_info(key,value) VALUES (?,?)",
                    params![KEY, actual],
                )?;
            }
            Ok(())
        })
    }

    /// The result and completed status are committed together; no intermediate
    /// filesystem effect or repeat request to recover a saved completed task.
    pub fn settle_raw_text(
        &self,
        expected: &Finalization,
        html: &str,
        partial: bool,
    ) -> Result<bool> {
        if html.is_empty() || !expected.debts().is_empty() {
            return Err("invalid raw translation settlement".into());
        }
        let mut payload = original(expected.payload())?;
        if expected.payload() != &payload {
            return Err("raw task already has a result".into());
        }
        let row = json!({"html":html,"partial":partial,"source_scope":sha(&payload.to_string()),
            "result_hash":sha(&json!([html,partial]).to_string())});
        payload.as_array_mut().expect("validated task").push(row);
        self.write(|tx| {
            if view(tx, expected.parent(), &expected.worker)?.as_ref() != Some(expected) {
                return Ok(false);
            }
            Ok(tx.execute(
                "UPDATE tasks SET status='completed',payload=? WHERE task_id=? AND worker_id=? AND status='in_progress'",
                params![payload.to_string(),expected.parent(),expected.worker],
            )? == 1)
        })
    }

    pub fn raw_text_results(&self) -> Result<Vec<Value>> {
        self.read(|conn| {
            let mut stmt = conn.prepare("SELECT task_id,payload FROM tasks WHERE status='completed' ORDER BY sequence,task_id")?;
            let mut rows = stmt.query([])?;
            let mut out = Vec::new();
            while let Some(row) = rows.next()? {
                let id: String = row.get(0)?;
                let payload: Value = serde_json::from_str(&row.get::<_,String>(1)?)?;
                let result = result(&payload)?;
                out.push(json!({"task_id":id,"task_payload":original(&payload)?,
                    "html":result["html"],"partial":result["partial"]}));
            }
            Ok(out)
        })
    }
}
