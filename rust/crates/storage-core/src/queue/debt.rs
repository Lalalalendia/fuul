//! Transactional debt ownership and local-finalization boundary.
use super::{debt_policy, debt_scope, schema::source_chars, state::Queue};
use crate::Result;
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Map, Value};
use std::collections::BTreeSet;

fn text<'a>(value: &'a Value, name: &str) -> Result<&'a str> {
    value[name]
        .as_str()
        .filter(|s| !s.is_empty())
        .ok_or_else(|| "missing debt identity".into())
}

fn timestamp(now: f64) -> Result<()> {
    if !now.is_finite() {
        return Err("invalid debt timestamp".into());
    }
    Ok(())
}

fn requeue_parents(conn: &Connection, parents: &BTreeSet<String>) -> Result<usize> {
    let mut count = 0;
    for parent in parents {
        count += conn.execute(
            "UPDATE tasks SET status='pending',worker_id=NULL,priority=1
             WHERE task_id=? AND status='held' AND NOT EXISTS(
                SELECT 1 FROM translation_debts WHERE parent_task_id=?
                AND status IN ('pending','in_progress'))",
            params![parent, parent],
        )?;
    }
    Ok(count)
}

pub(super) fn insert_debt(
    conn: &Connection,
    parent: &str,
    debt: &Value,
    now: f64,
) -> Result<String> {
    let id = text(debt, "debt_id")?;
    let kind = text(debt, "debt_kind")?;
    let job = debt["job_id"]
        .as_str()
        .filter(|s| !s.is_empty())
        .unwrap_or(id);
    let chapter = debt["chapter_path"].as_str().unwrap_or("");
    let mut payload = debt.get("payload").cloned().unwrap_or_else(|| json!({}));
    debt_scope::bind(&mut payload, parent, job, chapter, 1)?;
    conn.execute(
        "INSERT INTO translation_debts(debt_id,parent_task_id,debt_kind,job_id,chapter_path,
         payload_json,source_chars,status,created_at,updated_at) VALUES (?,?,?,?,?,?,?,'pending',?,?)",
        params![id, parent, kind, job, chapter, serde_json::to_string(&payload)?,
            source_chars(&payload), now, now],
    )?;
    Ok(id.to_owned())
}

struct Owned {
    parent: String,
    job: String,
    chapter: String,
    payload: Value,
    attempts: i64,
    kind: String,
    error: String,
}

fn owned(conn: &Connection, id: &str, worker: &str) -> Result<Option<Owned>> {
    let data = conn.query_row(
        "SELECT parent_task_id,job_id,chapter_path,payload_json,attempts,debt_kind,COALESCE(error,'')
         FROM translation_debts WHERE debt_id=? AND status='in_progress' AND worker_id=?",
        params![id, worker],
        |r| Ok((
            r.get::<_, String>(0)?, r.get::<_, String>(1)?, r.get::<_, String>(2)?,
            r.get::<_, String>(3)?, r.get::<_, i64>(4)?, r.get::<_, String>(5)?,
            r.get::<_, String>(6)?,
        )),
    ).optional()?;
    let Some((parent, job, chapter, payload, attempts, kind, error)) = data else {
        return Ok(None);
    };
    Ok(Some(Owned {
        parent,
        job,
        chapter,
        payload: serde_json::from_str(&payload)?,
        attempts,
        kind,
        error,
    }))
}

fn accept(conn: &Connection, id: &str, row: &Owned, result: &Value, now: f64) -> Result<()> {
    let expected = debt_scope::scope_hash(&row.parent, &row.job, &row.chapter, &row.payload)?;
    let stored = row.payload["scope_hash"].as_str().unwrap_or("");
    if (!stored.is_empty() && stored != expected) || result["scope_hash"] != expected {
        conn.execute(
            "UPDATE translation_debts SET status='failed',worker_id=NULL,updated_at=?,error=?
             WHERE debt_id=?",
            params![now, "INTERNAL_SCOPE_MISMATCH: debt result provenance не совпадает с durable source scope", id],
        )?;
    } else {
        conn.execute(
            "UPDATE translation_debts SET result_json=?,status='completed',worker_id=NULL,updated_at=?,error=NULL WHERE debt_id=?",
            params![serde_json::to_string(result)?, now, id],
        )?;
    }
    Ok(())
}

fn reject(
    conn: &Connection,
    id: &str,
    row: &Owned,
    error: &str,
    now: f64,
) -> Result<debt_policy::Retry> {
    let mut retry = debt_policy::evaluate(&row.kind, &row.payload, row.attempts, &row.error, error);
    if let Some(payload) = retry.expansion.as_mut() {
        debt_scope::bind(payload, &row.parent, &row.job, &row.chapter, 2)?;
        conn.execute(
            "UPDATE translation_debts SET payload_json=?,source_chars=? WHERE debt_id=?",
            params![serde_json::to_string(payload)?, source_chars(payload), id],
        )?;
    }
    conn.execute(
        "UPDATE translation_debts SET status=?,worker_id=NULL,attempts=?,updated_at=?,error=? WHERE debt_id=?",
        params![retry.status, retry.attempts, now, retry.error, id],
    )?;
    Ok(retry)
}

impl Queue {
    /// Defer an owned chapter; checkpoint and every debt row commit together.
    /// The caller assigns stable debt IDs; do not generate replacement IDs on retry.
    pub fn defer_debts(
        &self,
        parent: &str,
        worker: &str,
        recovery: &Value,
        debts: &[Value],
        now: f64,
    ) -> Result<Vec<String>> {
        timestamp(now)?;
        if debts.is_empty() {
            return Ok(Vec::new());
        }
        self.write(|tx| {
            let payload: Option<String> = tx.query_row(
                "SELECT payload FROM tasks WHERE task_id=? AND worker_id=? AND status='in_progress'",
                params![parent, worker], |r| r.get(0),
            ).optional()?;
            let Some(payload) = payload else {
                return Ok(Vec::new());
            };
            let checkpoint = debt_scope::checkpoint(&serde_json::from_str(&payload)?, recovery)?;
            tx.execute(
                "UPDATE tasks SET status='held',worker_id=NULL,payload=? WHERE task_id=?",
                params![serde_json::to_string(&checkpoint)?, parent],
            )?;
            debts.iter().map(|debt| insert_debt(tx, parent, debt, now)).collect()
        })
    }

    pub fn release_debts(
        &self,
        worker: &str,
        ids: &[String],
        error: &str,
        now: f64,
    ) -> Result<usize> {
        timestamp(now)?;
        self.write(|tx| {
            let mut parents = BTreeSet::new();
            let mut count = 0;
            let non_countable = debt_policy::non_countable(error);
            for id in ids {
                let Some(row) = owned(tx, id, worker)? else { continue };
                let attempts = row.attempts.saturating_add(i64::from(!non_countable));
                let status = if !non_countable && attempts >= 3 { "failed" } else { "pending" };
                count += tx.execute(
                    "UPDATE translation_debts SET status=?,worker_id=NULL,attempts=?,updated_at=?,error=? WHERE debt_id=?",
                    params![status, attempts, now, error, id],
                )?;
                parents.insert(row.parent);
            }
            requeue_parents(tx, &parents)?;
            Ok(count)
        })
    }

    pub fn complete_debts(
        &self,
        worker: &str,
        accepted: &Map<String, Value>,
        errors: &Map<String, Value>,
        now: f64,
    ) -> Result<Value> {
        timestamp(now)?;
        self.write(|tx| {
            let mut parents = BTreeSet::new();
            let mut flags: Map<String, Value> = Map::new();
            for (id, result) in accepted {
                let Some(row) = owned(tx, id, worker)? else {
                    continue;
                };
                accept(tx, id, &row, result, now)?;
                parents.insert(row.parent);
            }
            for (id, error) in errors {
                let Some(row) = owned(tx, id, worker)? else {
                    continue;
                };
                let retry = reject(tx, id, &row, error.as_str().unwrap_or(""), now)?;
                if let Some(flag) = retry.flag {
                    flag_id(&mut flags, flag, id);
                }
                if retry.status == "failed" {
                    flag_id(&mut flags, "terminal_failed", id);
                }
                parents.insert(row.parent);
            }
            let requeued = requeue_parents(tx, &parents)?;
            Ok(report(accepted.len(), errors.len(), requeued, flags))
        })
    }

    pub fn debt_results(&self, parent: &str) -> Result<Value> {
        self.read(|conn| {
            let mut stmt = conn.prepare(
                "SELECT debt_id,debt_kind,job_id,payload_json,result_json,status,error
                 FROM translation_debts WHERE parent_task_id=? ORDER BY created_at,debt_id",
            )?;
            let mut rows = stmt.query([parent])?;
            let mut completed = Vec::new();
            let mut failed = Vec::new();
            let mut total = 0;
            while let Some(row) = rows.next()? {
                total += 1;
                let id: String = row.get(0)?;
                let kind: String = row.get(1)?;
                let job: String = row.get(2)?;
                let payload: Value = serde_json::from_str(&row.get::<_, String>(3)?)?;
                let state: String = row.get(5)?;
                if state == "completed" {
                    if let Some(data) = row.get::<_, Option<String>>(4)? {
                        let mut result: Value = serde_json::from_str(&data)?;
                        result["debt_id"] = json!(id);
                        result["job_id"] = json!(job);
                        result["payload"] = payload;
                        completed.push(result);
                    }
                } else if state == "failed" {
                    failed.push(json!({"debt_id":id,"debt_kind":kind,"job_id":job,
                        "payload":payload,"error":row.get::<_, Option<String>>(6)?}));
                }
            }
            Ok(json!({"completed":completed,"failed":failed,"total":total}))
        })
    }
}

fn flag_id(flags: &mut Map<String, Value>, flag: &str, id: &str) {
    let ids = flags
        .entry(format!("{flag}_ids"))
        .or_insert_with(|| json!([]));
    ids.as_array_mut()
        .expect("internal flag list")
        .push(json!(id));
}

fn report(accepted: usize, errors: usize, requeued: usize, mut flags: Map<String, Value>) -> Value {
    for flag in [
        "terminal_failed",
        "stubborn_alignment_failed",
        "alignment_window_expanded",
        "expanded_alignment_failed",
        "missing_window_expanded",
        "expanded_missing_failed",
    ] {
        let key = format!("{flag}_ids");
        let ids = flags.entry(key).or_insert_with(|| json!([]));
        let count = ids.as_array().map_or(0, Vec::len);
        flags.insert(flag.to_owned(), json!(count));
    }
    let failed = flags["terminal_failed"].as_u64().unwrap_or(0) as usize;
    flags.insert("accepted".into(), json!(accepted));
    flags.insert("errors".into(), json!(errors));
    flags.insert("pending_retry".into(), json!(errors.saturating_sub(failed)));
    flags.insert("parents_requeued".into(), json!(requeued));
    flags.insert("parents_local_finalize".into(), json!(requeued));
    Value::Object(flags)
}

#[cfg(test)]
mod tests;
