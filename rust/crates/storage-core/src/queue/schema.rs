//! Original ChapterQueueManager schema with additive snapshot upgrades.
use crate::Result;
use rusqlite::{params, Connection};
use serde_json::Value;

const TABLES: &str = r#"
CREATE TABLE IF NOT EXISTS tasks (
task_id TEXT PRIMARY KEY,
payload TEXT NOT NULL,
status TEXT NOT NULL,
worker_id TEXT,
sequence INTEGER,
priority INTEGER DEFAULT 0 NOT NULL,
estimated_request_cost INTEGER NOT NULL DEFAULT 1,
task_type TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS task_errors (
error_id INTEGER PRIMARY KEY AUTOINCREMENT,
task_id TEXT NOT NULL,
error_type TEXT NOT NULL,
timestamp REAL NOT NULL,
FOREIGN KEY (task_id) REFERENCES tasks (task_id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS chunk_results (
task_id TEXT PRIMARY KEY,
translated_content TEXT NOT NULL,
provider_id TEXT NOT NULL,
FOREIGN KEY (task_id) REFERENCES tasks (task_id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS translation_debts (
debt_id TEXT PRIMARY KEY,
parent_task_id TEXT NOT NULL,
debt_kind TEXT NOT NULL,
job_id TEXT NOT NULL,
chapter_path TEXT NOT NULL,
payload_json TEXT NOT NULL,
source_chars INTEGER NOT NULL DEFAULT 0,
result_json TEXT,
status TEXT NOT NULL,
worker_id TEXT,
attempts INTEGER NOT NULL DEFAULT 0,
created_at REAL NOT NULL,
updated_at REAL NOT NULL,
error TEXT,
FOREIGN KEY (parent_task_id) REFERENCES tasks (task_id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS glossary_results (
id INTEGER PRIMARY KEY AUTOINCREMENT,
task_id TEXT NOT NULL,
timestamp REAL NOT NULL,
chapters_json TEXT,
original TEXT NOT NULL,
rus TEXT,
note TEXT
);
CREATE TABLE IF NOT EXISTS glossary_discovery_results (
id INTEGER PRIMARY KEY AUTOINCREMENT,
task_id TEXT NOT NULL,
candidate_order INTEGER NOT NULL,
normalized_original TEXT NOT NULL,
partial INTEGER NOT NULL DEFAULT 0,
candidate_json TEXT NOT NULL,
UNIQUE(task_id, normalized_original),
FOREIGN KEY (task_id) REFERENCES tasks (task_id) ON DELETE CASCADE
);
"#;

const INDEXES: &str = r#"
CREATE INDEX IF NOT EXISTS idx_status_seq ON tasks (status, priority DESC, sequence ASC);
CREATE INDEX IF NOT EXISTS idx_task_type_status ON tasks (task_type, status);
CREATE INDEX IF NOT EXISTS idx_task_errors_task_id ON task_errors (task_id);
CREATE INDEX IF NOT EXISTS idx_translation_debt_status ON translation_debts (status, created_at);
CREATE INDEX IF NOT EXISTS idx_translation_debt_parent ON translation_debts (parent_task_id, status);
CREATE INDEX IF NOT EXISTS idx_glossary_original ON glossary_results (original);
CREATE INDEX IF NOT EXISTS idx_glossary_original_normalized ON glossary_results (LOWER(TRIM(original)));
CREATE INDEX IF NOT EXISTS idx_glossary_discovery_normalized ON glossary_discovery_results (normalized_original);
"#;

fn has_column(conn: &Connection, table: &str, column: &str) -> Result<bool> {
    let sql = format!("PRAGMA table_info({table})");
    let mut statement = conn.prepare(&sql)?;
    let names = statement.query_map([], |row| row.get::<_, String>(1))?;
    for name in names {
        if name? == column {
            return Ok(true);
        }
    }
    Ok(false)
}

pub(crate) fn task_type(payload: &Value) -> &str {
    payload
        .as_array()
        .and_then(|values| values.first())
        .and_then(Value::as_str)
        .unwrap_or("unknown")
}

fn backfill_types(conn: &Connection) -> Result<()> {
    let mut stmt = conn.prepare("SELECT task_id,payload FROM tasks WHERE task_type=''")?;
    let rows = stmt
        .query_map([], |row| {
            Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?))
        })?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    drop(stmt);
    for (id, payload) in rows {
        let value = serde_json::from_str::<Value>(&payload).unwrap_or(Value::Null);
        conn.execute(
            "UPDATE tasks SET task_type=? WHERE task_id=?",
            params![task_type(&value), id],
        )?;
    }
    Ok(())
}

pub(crate) fn source_chars(payload: &Value) -> i64 {
    let source = payload["source_texts"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
        .map(|s| s.chars().count() as i64)
        .sum::<i64>();
    source
        + payload["current_translation"]
            .as_str()
            .map_or(0, |s| s.chars().count() as i64)
}

fn backfill_debts(conn: &Connection) -> Result<()> {
    let mut stmt = conn.prepare("SELECT debt_id,payload_json FROM translation_debts")?;
    let rows = stmt
        .query_map([], |row| {
            Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?))
        })?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    drop(stmt);
    for (id, payload) in rows {
        let value = serde_json::from_str::<Value>(&payload).unwrap_or(Value::Null);
        conn.execute(
            "UPDATE translation_debts SET source_chars=? WHERE debt_id=?",
            params![source_chars(&value), id],
        )?;
    }
    Ok(())
}

pub(crate) fn initialize(conn: &mut Connection) -> Result<()> {
    conn.pragma_update(None, "foreign_keys", true)?;
    let tx = conn.transaction()?;
    tx.execute_batch(TABLES)?;
    if !has_column(&tx, "tasks", "estimated_request_cost")? {
        tx.execute_batch(
            "ALTER TABLE tasks ADD COLUMN estimated_request_cost INTEGER NOT NULL DEFAULT 1",
        )?;
    }
    if !has_column(&tx, "tasks", "task_type")? {
        tx.execute_batch("ALTER TABLE tasks ADD COLUMN task_type TEXT NOT NULL DEFAULT ''")?;
    }
    backfill_types(&tx)?;
    if !has_column(&tx, "translation_debts", "source_chars")? {
        tx.execute_batch(
            "ALTER TABLE translation_debts ADD COLUMN source_chars INTEGER NOT NULL DEFAULT 0",
        )?;
        backfill_debts(&tx)?;
    }
    tx.execute_batch(INDEXES)?;
    tx.commit()?;
    Ok(())
}
