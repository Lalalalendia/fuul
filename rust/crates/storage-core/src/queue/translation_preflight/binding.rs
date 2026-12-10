//! Bind the context/ledger identity to the normal queue snapshot metadata.
use super::super::state::Queue;
use crate::{settings_io, Result};
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::Value;
use std::{fs, path::Path};

const KEY: &str = "fuul_translation_preflight_scope_v1";

fn saved(conn: &Connection) -> Result<Option<String>> {
    let has_meta: bool = conn.query_row(
        "SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta_info')",
        [],
        |row| row.get(0),
    )?;
    if !has_meta {
        return Ok(None);
    }
    Ok(conn
        .query_row("SELECT value FROM meta_info WHERE key=?", [KEY], |row| {
            row.get(0)
        })
        .optional()?)
}

fn save_ledger(project: &Path, ledger: &Value) -> Result<()> {
    let path = project.canonicalize()?.join("semantic_session_ledger.json");
    match fs::symlink_metadata(&path) {
        Ok(meta) if meta.is_file() && !meta.file_type().is_symlink() => {}
        Ok(_) => return Err("invalid semantic ledger file".into()),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => {}
        Err(error) => return Err(error.into()),
    }
    let _lock = settings_io::lock(&path)?;
    settings_io::write(&path, ledger)?;
    Ok(())
}

impl Queue {
    pub fn has_translation_preflight(&self) -> Result<bool> {
        self.read(|conn| Ok(saved(conn)?.is_some()))
    }

    pub(super) fn bind_translation_preflight(
        &self,
        scope: &str,
        project: &Path,
        ledger: &Value,
    ) -> Result<()> {
        self.write(|tx| {
            let previous = saved(tx)?;
            if previous.as_deref().is_some_and(|s| s != scope) {
                return Err("translation session context/ledger identity changed".into());
            }
            if previous.is_none() {
                let started: bool = tx.query_row(
                    "SELECT EXISTS(SELECT 1 FROM tasks WHERE status<>'pending')
                     OR EXISTS(SELECT 1 FROM translation_debts)
                     OR EXISTS(SELECT 1 FROM task_errors)",
                    [],
                    |row| row.get(0),
                )?;
                if started {
                    return Err("cannot attach new semantic canon to started translation".into());
                }
            }
            save_ledger(project, ledger)?;
            tx.execute_batch(
                "CREATE TABLE IF NOT EXISTS meta_info (key TEXT PRIMARY KEY,value TEXT)",
            )?;
            tx.execute(
                "INSERT OR REPLACE INTO meta_info(key,value) VALUES (?,?)",
                params![KEY, scope],
            )?;
            Ok(())
        })
    }
}
