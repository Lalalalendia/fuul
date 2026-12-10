//! Context-only session admission and immutable snapshot binding.
use super::super::state::Queue;
use crate::Result;
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::Value;
use std::collections::HashSet;

const KEY: &str = "fuul_context_session_scope_v1";

fn validate(conn: &Connection, epub: &str, bound: bool) -> Result<()> {
    let mut seen = HashSet::new();
    let mut stmt = conn.prepare("SELECT payload,status FROM tasks")?;
    let mut rows = stmt.query([])?;
    while let Some(row) = rows.next()? {
        let payload: Value = serde_json::from_str(&row.get::<_, String>(0)?)?;
        let status: String = row.get(1)?;
        if payload[0] != "chapter_context_task"
            || payload[1] != epub
            || (!bound && status != "pending")
        {
            return Err("mixed or unbound active context session".into());
        }
        let chapters = payload[2]
            .as_array()
            .filter(|v| !v.is_empty())
            .ok_or("empty context batch")?;
        for value in chapters {
            let chapter = value
                .as_str()
                .filter(|s| !s.is_empty())
                .ok_or("invalid chapter path")?;
            if !seen.insert(chapter.replace('\\', "/")) {
                return Err("duplicate context chapter across tasks".into());
            }
        }
    }
    Ok(())
}

impl Queue {
    pub fn bind_context_session(&self, epub: &str, scope: &str) -> Result<()> {
        if scope.is_empty() {
            return Err("empty context session scope".into());
        }
        self.write(|tx| {
            let debts: bool =
                tx.query_row("SELECT EXISTS(SELECT 1 FROM translation_debts)", [], |r| {
                    r.get(0)
                })?;
            if debts {
                return Err("context session cannot contain translation debts".into());
            }
            tx.execute_batch(
                "CREATE TABLE IF NOT EXISTS meta_info (key TEXT PRIMARY KEY,value TEXT)",
            )?;
            let saved: Option<String> = tx
                .query_row("SELECT value FROM meta_info WHERE key=?", [KEY], |r| {
                    r.get(0)
                })
                .optional()?;
            if saved.as_deref().is_some_and(|s| s != scope) {
                return Err("context session scope changed".into());
            }
            validate(tx, epub, saved.is_some())?;
            if saved.is_none() {
                tx.execute(
                    "INSERT INTO meta_info(key,value) VALUES (?,?)",
                    params![KEY, scope],
                )?;
            }
            Ok(())
        })
    }
}
