//! Original EmergencyTask transition, atomic parent failure + children +
//! inherited dominant error. Explicit generation binding prevents mixing
//! unrelated tasks with the same internal chapter path.
use super::{
    finalization::{view, Finalization},
    state::Queue,
};
use crate::Result;
use fuul_source_core::{chapter_context::sha, emergency_chunk, epub_import};
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Value};
use std::{collections::HashSet, path::Path};

fn dominant(conn: &Connection, parent: &str) -> Result<Option<String>> {
    Ok(conn.query_row(
        "SELECT error_type FROM task_errors WHERE task_id=? GROUP BY error_type ORDER BY COUNT(*) DESC,MIN(error_id) ASC LIMIT 1",
        [parent], |row| row.get(0)).optional()?)
}

fn children(expected: &Finalization, source: &str, ids: &[String]) -> Result<Vec<Value>> {
    let parent = expected.payload();
    let parts = emergency_chunk::plan(source)?;
    if ids.len() != parts.chunks.len()
        || ids
            .iter()
            .any(|id| id.is_empty() || id == expected.parent())
        || ids.iter().collect::<HashSet<_>>().len() != ids.len()
    {
        return Err("invalid emergency child task identities".into());
    }
    Ok(parts.chunks.iter().enumerate().map(|(index,chunk)| json!([
        "epub_chunk",parent[1],parent[2],chunk,index,parts.chunks.len(),parts.prefix,parts.suffix,
        {"_fuul_emergency":{"parent":expected.parent(),"source_hash":sha(source)}}
    ])).collect())
}

pub(super) fn apply(
    conn: &Connection,
    expected: &Finalization,
    ids: &[String],
    now: f64,
) -> Result<()> {
    let parent = expected.parent();
    let payload = expected.payload();
    if payload[0] != "epub"
        || expected
            .debts()
            .iter()
            .any(|debt| matches!(debt["status"].as_str(), Some("pending" | "in_progress")))
    {
        return Err("emergency split requires an owned EPUB without active debts".into());
    }
    let epub = payload[1].as_str().ok_or("missing EPUB path")?;
    let chapter = payload[2].as_str().ok_or("missing chapter path")?;
    let source = epub_import::read_original_chapter(Path::new(epub), chapter)?;
    let children = children(expected, &source, ids)?;
    if epub_import::read_original_chapter(Path::new(epub), chapter)? != source {
        return Err("source changed during emergency split".into());
    }
    let error = dominant(conn, parent)?;
    for (id, payload) in ids.iter().zip(&children) {
        conn.execute(
            "INSERT INTO tasks(task_id,payload,status,priority,sequence,task_type) VALUES (?,?,'pending',1,?,'epub_chunk')",
            params![id,serde_json::to_string(payload)?,now])?;
        if let Some(error) = &error {
            conn.execute(
                "INSERT INTO task_errors(task_id,error_type,timestamp) VALUES (?,?,?)",
                params![id, error, now],
            )?;
        }
    }
    conn.execute(
        "UPDATE tasks SET status='failed',worker_id=NULL WHERE task_id=?",
        [parent],
    )?;
    Ok(())
}

impl Queue {
    /// Call only after the worker retry policy has authorized chunking.
    /// The caller supplies stable IDs; Python-compatible UUIDs are recommended.
    /// No new task is visible until the failed parent and all children commit.
    pub fn split_emergency(
        &self,
        parent: &str,
        worker: &str,
        ids: &[String],
        now: f64,
    ) -> Result<bool> {
        if !now.is_finite() {
            return Err("invalid emergency timestamp".into());
        }
        let Some(expected) = self.finalization_view(parent, worker)? else {
            return Ok(false);
        };
        self.write(|tx| {
            if view(tx, parent, worker)?.as_ref() != Some(&expected) {
                return Ok(false);
            }
            apply(tx, &expected, ids, now)?;
            Ok(true)
        })
    }
}
