//! Local ChunkAssembler. Evidence is not removed before project persistence.
//! A failed local write, stale set or restart can be retried without Gemini.
use super::{
    chunk_rows::{ready, ChunkSet},
    state::Queue,
};
use crate::{
    epub_project::{persist_emergency, ProjectChapter},
    Result,
};
use fuul_source_core::{chapter_context::sha, emergency_chunk, epub_import};
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Value};
use std::path::Path;

pub struct AssemblyTarget<'a> {
    pub project: &'a Path,
    pub output_directory: &'a Path,
    /// Map provider ID -> original configured filename suffix.
    pub provider_suffixes: &'a Value,
    pub completed_id: &'a str,
    pub overwrite: bool,
    pub now: f64,
}

fn source(set: &ChunkSet) -> Result<String> {
    let source = epub_import::read_original_chapter(Path::new(&set.epub), &set.chapter)?;
    if set.parent.is_some() {
        let parts = emergency_chunk::plan(&source)?;
        let first = &set.rows[0].payload;
        if first[8]["_fuul_emergency"]["source_hash"] != sha(&source)
            || first[6] != parts.prefix
            || first[7] != parts.suffix
            || set
                .rows
                .iter()
                .map(|row| row.payload[3].as_str().unwrap_or(""))
                .collect::<Vec<_>>()
                != parts.chunks
        {
            return Err("emergency generation source changed".into());
        }
    }
    Ok(source)
}

fn parents(conn: &Connection, set: &ChunkSet) -> Result<Vec<String>> {
    let mut stmt = conn.prepare("SELECT task_id,payload FROM tasks WHERE status='failed' AND task_type='epub' ORDER BY task_id")?;
    let rows = stmt.query_map([], |row| {
        Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?))
    })?;
    let mut matched = Vec::new();
    for row in rows {
        let (id, raw) = row?;
        let payload: Value = serde_json::from_str(&raw)?;
        if payload[0] == "epub" && payload[1] == set.epub && payload[2] == set.chapter {
            if set.parent.as_ref().is_none_or(|parent| *parent == id) {
                matched.push(id);
            }
        }
    }
    if set.parent.is_some() && matched.len() != 1 || set.parent.is_none() && matched.len() > 1 {
        return Err("ambiguous or missing failed emergency parent".into());
    }
    Ok(matched)
}

fn replace(conn: &Connection, set: &ChunkSet, parents: &[String], id: &str) -> Result<()> {
    for row in &set.rows {
        if conn.execute(
            "DELETE FROM tasks WHERE task_id=? AND status='completed'",
            [&row.id],
        )? != 1
        {
            return Err("emergency completed child changed".into());
        }
    }
    for parent in parents {
        if conn.execute(
            "DELETE FROM tasks WHERE task_id=? AND status='failed'",
            [parent],
        )? != 1
        {
            return Err("emergency failed parent changed".into());
        }
    }
    conn.execute(
        "INSERT INTO tasks(task_id,payload,status,sequence,task_type)
         VALUES (?,?,'completed',(SELECT COALESCE(MAX(sequence)+1,0) FROM tasks WHERE status='completed'),'epub')",
        params![id,serde_json::to_string(&json!(["epub",set.epub,set.chapter]))?])?;
    Ok(())
}

fn register(set: &ChunkSet, target: AssemblyTarget<'_>, source: &str) -> Result<Value> {
    let first = &set.rows[0].payload;
    let chunks = set
        .rows
        .iter()
        .map(|row| row.payload[3].as_str().unwrap_or(""))
        .collect::<Vec<_>>();
    let translated = set
        .rows
        .iter()
        .map(|row| row.translated.as_deref().unwrap_or(""))
        .collect::<Vec<_>>();
    let html = emergency_chunk::assemble(
        source,
        &set.chapter,
        first[6].as_str().unwrap_or(""),
        first[7].as_str().unwrap_or(""),
        &chunks,
        &translated,
    )?;
    let provider = set.provider();
    let suffix = target.provider_suffixes[provider]
        .as_str()
        .unwrap_or("_translated.html");
    let review = json!({"status":"READY_FOR_REVIEW","chapter_path":set.chapter,"epub_path":set.epub,"html":html});
    persist_emergency(ProjectChapter {
        project: target.project,
        output_directory: target.output_directory,
        epub: &set.epub,
        chapter: &set.chapter,
        suffix,
        provider: Some(provider),
        source,
        review: &review,
        overwrite: target.overwrite,
        now: target.now,
    })
}

impl Queue {
    pub fn ready_chunk_sets(&self) -> Result<Vec<ChunkSet>> {
        self.read(ready)
    }

    pub fn assemble_chunks(
        &self,
        expected: &ChunkSet,
        target: AssemblyTarget<'_>,
    ) -> Result<Option<Value>> {
        if target.completed_id.is_empty()
            || !target.now.is_finite()
            || !target.provider_suffixes.is_object()
        {
            return Err("invalid assembly target".into());
        }
        self.write(|tx| {
            if !ready(tx)?.contains(expected) {
                return Ok(None);
            }
            let exists: Option<i64> = tx
                .query_row(
                    "SELECT 1 FROM tasks WHERE task_id=?",
                    [target.completed_id],
                    |row| row.get(0),
                )
                .optional()?;
            if exists.is_some() {
                return Err("assembled task identity already exists".into());
            }
            let parents = parents(tx, expected)?;
            let source = source(expected)?;
            let id = target.completed_id;
            let result = register(expected, target, &source)?;
            replace(tx, expected, &parents, id)?;
            Ok(Some(result))
        })
    }
}
