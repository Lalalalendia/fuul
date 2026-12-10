//! Initial local terms and terminal export bound to one explicit project scope.
use super::{super::state::Queue, history};
use crate::Result;
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Value};
use std::collections::BTreeSet;

const KEY: &str = "fuul_glossary_project_scope_v1";

pub struct GlossaryExport {
    initial: Vec<Value>,
    rows: Vec<Value>,
    paths: Vec<String>,
    scope: String,
    mode: String,
}

impl GlossaryExport {
    pub fn initial(&self) -> &[Value] {
        &self.initial
    }

    pub fn rows(&self) -> &[Value] {
        &self.rows
    }

    pub fn paths(&self) -> &[String] {
        &self.paths
    }

    pub fn scope(&self) -> &str {
        &self.scope
    }

    pub fn mode(&self) -> &str {
        &self.mode
    }
}

fn binding(conn: &Connection) -> Result<Option<String>> {
    Ok(conn
        .query_row("SELECT value FROM meta_info WHERE key=?", [KEY], |row| {
            row.get(0)
        })
        .optional()?)
}

fn initial(conn: &Connection) -> Result<Vec<Value>> {
    let mut stmt = conn.prepare(
        "SELECT original,rus,note FROM glossary_results WHERE task_id='initial' ORDER BY id",
    )?;
    let mut rows = stmt.query([])?;
    let mut out = Vec::new();
    while let Some(row) = rows.next()? {
        out.push(json!({"original":row.get::<_,String>(0)?,
            "rus":row.get::<_,String>(1)?,"note":row.get::<_,String>(2)?}));
    }
    Ok(out)
}

fn paths(conn: &Connection) -> Result<Vec<String>> {
    let mut stmt = conn.prepare("SELECT payload,status FROM tasks ORDER BY sequence,task_id")?;
    let mut rows = stmt.query([])?;
    let mut paths = BTreeSet::new();
    let mut seen = false;
    while let Some(row) = rows.next()? {
        let payload: Value = serde_json::from_str(&row.get::<_, String>(0)?)?;
        let status: String = row.get(1)?;
        if status != "completed" || payload[0] != "glossary_batch_task" {
            return Err("glossary session not completely settled".into());
        }
        match payload[3]["phase"].as_str() {
            Some("discovery") => {
                seen = true;
                for chapter in payload[2].as_array().ok_or("missing chapter paths")? {
                    let chapter = chapter
                        .as_str()
                        .filter(|s| !s.is_empty())
                        .ok_or("invalid chapter path")?;
                    paths.insert(chapter.to_owned());
                }
            }
            Some("canonization") => {}
            _ => return Err("unknown glossary phase".into()),
        }
    }
    if !seen || paths.is_empty() {
        return Err("missing completed glossary discovery".into());
    }
    Ok(paths.into_iter().collect())
}

impl Queue {
    /// Seed only untouched discovery work. Reuse the original initial history
    /// convention, never copy advisory references from other books.
    pub fn bind_glossary_project(&self, scope: &str, rows: &[Value]) -> Result<()> {
        if scope.is_empty() {
            return Err("empty project scope".into());
        }
        self.write(|tx| {
            tx.execute_batch("CREATE TABLE IF NOT EXISTS meta_info (key TEXT PRIMARY KEY,value TEXT)")?;
            let untouched: bool = tx.query_row(
                "SELECT EXISTS(SELECT 1 FROM tasks)
                 AND NOT EXISTS(SELECT 1 FROM tasks WHERE status<>'pending' OR task_type<>'glossary_batch_task')
                 AND NOT EXISTS(SELECT 1 FROM glossary_results)
                 AND NOT EXISTS(SELECT 1 FROM glossary_discovery_results)
                 AND NOT EXISTS(SELECT 1 FROM task_errors)
                 AND NOT EXISTS(SELECT 1 FROM translation_debts)",
                [],
                |row| row.get(0),
            )?;
            if !untouched || binding(tx)?.is_some() {
                return Err("glossary queue already started or bound".into());
            }
            for row in rows {
                let key = row["original"].as_str().filter(|s| !s.trim().is_empty()).ok_or("invalid initial term")?;
                let rus = row["rus"].as_str().ok_or("invalid initial translation")?;
                let note = row["note"].as_str().ok_or("invalid initial note")?;
                tx.execute(
                    "INSERT INTO glossary_results(task_id,timestamp,chapters_json,original,rus,note)
                     VALUES ('initial',0,'[]',?,?,?)",
                    params![key,rus,note],
                )?;
            }
            tx.execute("INSERT INTO meta_info(key,value) VALUES (?,?)", params![KEY,scope])?;
            Ok(())
        })
    }

    pub fn check_glossary_project(&self, scope: &str) -> Result<()> {
        self.read(|conn| {
            if binding(conn)?.as_deref() != Some(scope) {
                return Err("glossary snapshot belongs to another or unbound project".into());
            }
            Ok(())
        })
    }

    pub fn export_project_glossary(&self, scope: &str, mode: &str) -> Result<GlossaryExport> {
        self.read(|conn| {
            if binding(conn)?.as_deref() != Some(scope) {
                return Err("glossary project binding mismatch".into());
            }
            Ok(GlossaryExport {
                initial: initial(conn)?,
                rows: history::rows(conn, mode, true)?,
                paths: paths(conn)?,
                scope: scope.to_owned(),
                mode: mode.to_owned(),
            })
        })
    }
}
