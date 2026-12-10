//! Coherent recovery summary; aggregate materialized source costs in SQLite.
use super::state::Queue;
use crate::Result;
use rusqlite::Connection;
use serde_json::{json, Value};
use std::collections::BTreeMap;

#[derive(Default)]
struct Counts {
    by_kind: BTreeMap<String, i64>,
    chars_by_kind: BTreeMap<String, i64>,
    count: i64,
    chars: i64,
}

impl Counts {
    fn add(&mut self, kind: &str, count: i64, chars: i64) {
        *self.by_kind.entry(kind.to_owned()).or_default() += count;
        *self.chars_by_kind.entry(kind.to_owned()).or_default() += chars;
        self.count += count;
        self.chars += chars;
    }
}

fn summary(conn: &Connection) -> Result<Value> {
    let mut statement = conn.prepare(
        "SELECT debt_kind,status,COUNT(*),COALESCE(SUM(source_chars),0),MIN(created_at)
         FROM translation_debts WHERE status IN ('pending','in_progress')
         GROUP BY debt_kind,status",
    )?;
    let mut rows = statement.query([])?;
    let mut pending = Counts::default();
    let mut active = Counts::default();
    let mut oldest: Option<f64> = None;
    while let Some(row) = rows.next()? {
        let kind: String = row.get(0)?;
        let state: String = row.get(1)?;
        let count = row.get(2)?;
        let chars = row.get(3)?;
        active.add(&kind, count, chars);
        if state == "pending" {
            pending.add(&kind, count, chars);
            if let Some(created) = row.get::<_, Option<f64>>(4)? {
                oldest = Some(oldest.map_or(created, |prior| prior.min(created)));
            }
        }
    }
    let (parents, closable): (i64, i64) = conn.query_row(
        "SELECT COUNT(*),COALESCE(SUM(CASE WHEN active_count=1 AND pending_count=1 THEN 1 ELSE 0 END),0)
         FROM (SELECT parent_task_id,COUNT(*) AS active_count,
         SUM(CASE WHEN status='pending' THEN 1 ELSE 0 END) AS pending_count
         FROM translation_debts WHERE status IN ('pending','in_progress') GROUP BY parent_task_id)",
        [],
        |row| Ok((row.get(0)?, row.get(1)?)),
    )?;
    Ok(json!({
        "pending_count":pending.count,"active_count":active.count,"source_chars":pending.chars,
        "pending_by_kind":pending.by_kind,"pending_source_chars_by_kind":pending.chars_by_kind,
        "source_chars_by_kind":active.chars_by_kind,"by_kind":active.by_kind,
        "parent_count":parents,"closable_parent_count":closable,"oldest_pending_created_at":oldest
    }))
}

impl Queue {
    /// One revision-consistent view; managed producers are supplied by the
    /// manager, not inferred from a temporary gap in the SQL queue.
    pub fn recovery_view(&self, managed_producer_active: bool) -> Result<Value> {
        let mut view = self.cached_recovery(|conn| {
            let primary: bool = conn.query_row(
                "SELECT EXISTS(SELECT 1 FROM tasks WHERE status IN ('pending','in_progress')
                 AND task_type IN ('epub','epub_batch','epub_chunk','raw_text_translation')
                 AND payload NOT LIKE '%\"recovery_checkpoint\"%')",
                [],
                |row| row.get(0),
            )?;
            let executable: bool = conn.query_row(
                "SELECT EXISTS(SELECT 1 FROM tasks WHERE status='pending')
                 OR EXISTS(SELECT 1 FROM translation_debts WHERE status='pending')",
                [],
                |row| row.get(0),
            )?;
            Ok(json!({"summary":summary(conn)?,"primary_active":primary,"executable":executable}))
        })?;
        if managed_producer_active {
            view["primary_active"] = json!(true);
        }
        Ok(view)
    }
}

fn status_counts(conn: &Connection, sql: &str) -> Result<Value> {
    let mut stmt = conn.prepare(sql)?;
    let mut rows = stmt.query([])?;
    let mut counts = serde_json::Map::new();
    while let Some(row) = rows.next()? {
        let status: String = row.get(0)?;
        let count: i64 = row.get(1)?;
        counts.insert(status, json!(count));
    }
    Ok(Value::Object(counts))
}

impl Queue {
    /// Distinguish an exhausted execution queue from held, failed and
    /// locally unassembled work. The runtime reads this after worker drain.
    pub fn session_work(&self) -> Result<Value> {
        self.read(|conn| {
            let tasks = status_counts(conn, "SELECT status,COUNT(*) FROM tasks GROUP BY status")?;
            let debts = status_counts(
                conn,
                "SELECT status,COUNT(*) FROM translation_debts GROUP BY status",
            )?;
            let fragments: i64 = conn.query_row(
                "SELECT COUNT(*) FROM tasks WHERE task_type='epub_chunk' AND status='completed'",
                [],
                |row| row.get(0),
            )?;
            Ok(json!({"tasks":tasks,"debts":debts,"retained_completed_chunks":fragments}))
        })
    }
}
