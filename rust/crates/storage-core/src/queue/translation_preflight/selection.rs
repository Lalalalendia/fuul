//! Select the original chapter set from all translation queue states.
use crate::Result;
use rusqlite::Connection;
use serde_json::Value;
use std::{collections::BTreeSet, path::Path};

fn add(paths: &mut BTreeSet<String>, value: &Value) -> Result<()> {
    let path = value
        .as_str()
        .filter(|s| !s.is_empty())
        .ok_or("invalid translation chapter")?;
    paths.insert(path.replace('\\', "/"));
    Ok(())
}

pub(super) fn chapters(conn: &Connection, epub: &Path) -> Result<Vec<String>> {
    let mut paths = BTreeSet::new();
    let mut stmt = conn.prepare("SELECT payload FROM tasks")?;
    let mut rows = stmt.query([])?;
    while let Some(row) = rows.next()? {
        let payload: Value = serde_json::from_str(&row.get::<_, String>(0)?)?;
        let task = payload[0].as_str().ok_or("invalid translation task")?;
        if task == "repair_verify_task" {
            // Auxiliary verification is not a new source-context observation.
            continue;
        }
        if payload[1].as_str() != epub.to_str() {
            return Err("translation task belongs to another EPUB".into());
        }
        match task {
            "epub" | "epub_chunk" => add(&mut paths, &payload[2])?,
            "epub_batch" => {
                for value in payload[2].as_array().ok_or("invalid translation batch")? {
                    add(&mut paths, value)?;
                }
            }
            _ => return Err("non-translation task in context-bound session".into()),
        }
    }
    if paths.is_empty() {
        return Err("no source chapters for translation preflight".into());
    }
    Ok(paths.into_iter().collect())
}
