//! Same-kind debt packs ordered by the smallest unresolved parent first.
use super::state::Queue;
use crate::Result;
use rusqlite::{params, Row};
use serde_json::{json, Value};

fn candidate(row: &Row<'_>) -> rusqlite::Result<Value> {
    let data: String = row.get("payload_json")?;
    let payload: Value = serde_json::from_str(&data).unwrap_or_else(|_| json!({}));
    let unresolved: i64 = row.get("unresolved_count")?;
    Ok(json!({
        "debt_id":row.get::<_, String>("debt_id")?,
        "parent_task_id":row.get::<_, String>("parent_task_id")?,
        "debt_kind":row.get::<_, String>("debt_kind")?,
        "job_id":row.get::<_, String>("job_id")?,
        "chapter_path":row.get::<_, String>("chapter_path")?,
        "payload_json":data,"payload":payload,
        "source_chars":row.get::<_, i64>("source_chars")?,
        "result_json":row.get::<_, Option<String>>("result_json")?,
        "status":row.get::<_, String>("status")?,
        "worker_id":row.get::<_, Option<String>>("worker_id")?,
        "attempts":row.get::<_, i64>("attempts")?,
        "created_at":row.get::<_, f64>("created_at")?,
        "updated_at":row.get::<_, f64>("updated_at")?,
        "error":row.get::<_, Option<String>>("error")?,
        "unresolved_count":unresolved,"closes_parent":unresolved==1
    }))
}

impl Queue {
    /// The first job may exceed the character cap, as in Python. Alignment
    /// uses session-wide feedback-first ordering: at most one active pack.
    pub fn claim_debts(
        &self,
        worker: &str,
        max_jobs: usize,
        max_chars: i64,
        now: f64,
    ) -> Result<Vec<Value>> {
        if worker.is_empty() || !now.is_finite() {
            return Err("invalid debt claim identity".into());
        }
        self.write(|tx| {
            let mut statement = tx.prepare(
                "WITH active_parent_counts AS (
                    SELECT parent_task_id,COUNT(*) AS unresolved_count FROM translation_debts
                    WHERE status IN ('pending','in_progress') GROUP BY parent_task_id
                 )
                 SELECT debt.*,parent.unresolved_count FROM translation_debts debt
                 JOIN active_parent_counts parent ON parent.parent_task_id=debt.parent_task_id
                 WHERE debt.status='pending'
                 ORDER BY parent.unresolved_count ASC,debt.created_at,debt.debt_id",
            )?;
            let rows = statement.query_map([], candidate)?.collect::<rusqlite::Result<Vec<_>>>()?;
            let Some(first) = rows.first() else {
                return Ok(Vec::new());
            };
            let kind = first["debt_kind"].clone();
            let alignment_active: bool = tx.query_row(
                "SELECT EXISTS(SELECT 1 FROM translation_debts WHERE debt_kind='alignment' AND status='in_progress')",
                [],
                |row| row.get(0),
            )?;
            if kind == "alignment" && alignment_active {
                return Ok(Vec::new());
            }
            let selected = select(rows, &kind, max_jobs.max(1), max_chars.max(1));
            for item in &selected {
                let id = item["debt_id"].as_str().ok_or("missing debt ID")?;
                tx.execute(
                    "UPDATE translation_debts SET status='in_progress',worker_id=?,updated_at=?
                     WHERE debt_id=? AND status='pending'",
                    params![worker, now, id],
                )?;
            }
            Ok(selected)
        })
    }
}

fn select(rows: Vec<Value>, kind: &Value, max_jobs: usize, max_chars: i64) -> Vec<Value> {
    let mut selected = Vec::new();
    let mut total = 0_i64;
    for row in rows {
        if &row["debt_kind"] != kind || selected.len() >= max_jobs {
            continue;
        }
        let chars = row["source_chars"].as_i64().unwrap_or(0).max(0);
        let next = total.saturating_add(chars);
        if !selected.is_empty() && next > max_chars {
            continue;
        }
        total = next;
        selected.push(row);
    }
    selected
}
