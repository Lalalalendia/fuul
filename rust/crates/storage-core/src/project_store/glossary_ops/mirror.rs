//! Original exact first-occurrence SQLite projection; preserve raw file history.
use super::super::base::query;
use crate::{queue::glossary::GlossaryExport, Result};
use rusqlite::{params, Connection};
use serde_json::{json, Value};
use std::collections::BTreeMap;

pub(super) type Signature = BTreeMap<String, (String, String)>;

pub(super) fn rows(conn: &Connection, project: i64) -> Result<Vec<Value>> {
    query(conn,
        "SELECT original,rus,note FROM project_glossary WHERE project_id=? ORDER BY original COLLATE NOCASE ASC,original ASC",
        [project],
    )
}

fn fields(row: &Value) -> Option<(&str, &str, &str)> {
    let original = row["original"].as_str()?;
    if original.trim().is_empty() {
        return None;
    }
    let rus = row["rus"]
        .as_str()
        .filter(|s| !s.is_empty())
        .or_else(|| row["translation"].as_str())
        .unwrap_or("");
    Some((original, rus, row["note"].as_str().unwrap_or("")))
}

pub(super) fn normalized(rows: &[Value]) -> Result<Vec<Value>> {
    rows.iter()
        .map(|row| {
            let (original, rus, note) = fields(row).ok_or("invalid project glossary row")?;
            Ok(json!({"original":original,"rus":rus,"note":note}))
        })
        .collect()
}

pub(super) fn signature(rows: &[Value]) -> Signature {
    let mut result = BTreeMap::new();
    for row in rows {
        if let Some((original, rus, note)) = fields(row) {
            result
                .entry(original.trim().to_owned())
                .or_insert_with(|| (rus.to_owned(), note.to_owned()));
        }
    }
    result
}

/// File history may contain multiple versions with identical source keys.
/// Compare every normalized row in order, not only the SQL projection.
pub(super) fn check_file(current: &[Value], export: &GlossaryExport) -> Result<()> {
    let current = normalized(current)?;
    if current.is_empty()
        || current == normalized(export.initial())?
        || current == normalized(export.rows())?
    {
        return Ok(());
    }
    Err("project glossary history changed since session start".into())
}

pub(super) fn check(current: &[Value], export: &GlossaryExport) -> Result<()> {
    let actual = normalized(current)?;
    let before = signature(export.initial());
    let after = signature(export.rows());
    let actual = signature(&actual);
    // An empty mirror may be repaired from the captured initial/target. A
    // populated but unrelated mirror is never overwritten automatically.
    if actual.is_empty() || actual == before || actual == after {
        return Ok(());
    }
    Err("project glossary changed since session start".into())
}

pub(super) fn replace(conn: &Connection, project: i64, target: &Signature) -> Result<()> {
    conn.execute("DELETE FROM project_glossary WHERE project_id=?", [project])?;
    for (original, (rus, note)) in target {
        conn.execute(
            "INSERT INTO project_glossary(project_id,original,rus,note) VALUES (?,?,?,?)",
            params![project, original, rus, note],
        )?;
    }
    Ok(())
}
