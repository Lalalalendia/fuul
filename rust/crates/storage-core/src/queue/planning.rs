//! Explicit initial-queue replacement, preserving Python's first occurrence
//! of each EPUB chapter across single and batch tasks.
use super::{schema::task_type, state::Queue};
use crate::Result;
use rusqlite::params;
use serde_json::Value;
use std::collections::HashSet;

pub struct SeedReport {
    pub inserted: usize,
    pub dropped_chapters: usize,
}

type Task<'a> = (&'a str, Value);
type Seen = HashSet<(String, String)>;

fn chapter_key(book: &Value, chapter: &Value) -> Result<(String, String)> {
    let path = |value: &Value| {
        value
            .as_str()
            .map(|s| s.replace('\\', "/"))
            .ok_or("invalid chapter path")
    };
    Ok((path(book)?, path(chapter)?))
}

fn unique_batch(payload: &mut Value, seen: &mut Seen) -> Result<usize> {
    let book = payload[1].clone();
    let chapters = payload[2].as_array_mut().ok_or("invalid EPUB batch")?;
    let mut retained = Vec::new();
    let mut dropped = 0;
    for chapter in chapters.drain(..) {
        if seen.insert(chapter_key(&book, &chapter)?) {
            retained.push(chapter);
        } else {
            dropped += 1;
        }
    }
    *chapters = retained;
    Ok(dropped)
}

fn normalize(tasks: &[(String, Value)]) -> Result<(Vec<Task<'_>>, usize)> {
    let mut seen = Seen::new();
    let mut planned = Vec::new();
    let mut dropped = 0;
    for (id, value) in tasks {
        if value.is_null() || value.as_array().is_some_and(Vec::is_empty) {
            continue;
        }
        if id.is_empty() || !value.is_array() || task_type(value) == "unknown" {
            return Err("invalid initial task".into());
        }
        let mut payload = value.clone();
        match task_type(value) {
            "epub" => {
                if !seen.insert(chapter_key(&payload[1], &payload[2])?) {
                    dropped += 1;
                    continue;
                }
            }
            "epub_batch" => {
                dropped += unique_batch(&mut payload, &mut seen)?;
                if payload[2].as_array().is_some_and(Vec::is_empty) {
                    continue;
                }
            }
            _ => {}
        }
        planned.push((id.as_str(), payload));
    }
    Ok((planned, dropped))
}

fn error_counts(history: &Value) -> Result<Vec<(&str, i64)>> {
    let mut counts = Vec::new();
    if let Some(errors) = history["errors"].as_object() {
        for (kind, count) in errors {
            let count = count.as_i64().ok_or("invalid initial error count")?;
            if count < 0 {
                return Err("negative initial error count".into());
            }
            counts.push((kind.as_str(), count));
        }
    }
    Ok(counts)
}

impl Queue {
    /// Equivalent to set_pending_tasks: explicitly replace the task set.
    /// The caller assigns stable unique IDs. An invalid input or insert
    /// rolls back the entire operation, including the deletion of old work.
    pub fn replace_initial(
        &self,
        tasks: &[(String, Value)],
        history: &Value,
        now: f64,
    ) -> Result<SeedReport> {
        if !now.is_finite() {
            return Err("invalid initial error timestamp".into());
        }
        let (planned, dropped_chapters) = normalize(tasks)?;
        let counts = error_counts(history)?;
        self.write(|tx| {
            tx.execute_batch("DELETE FROM tasks; DELETE FROM task_errors;")?;
            let mut insert = tx.prepare(
                "INSERT INTO tasks(task_id,payload,status,sequence,task_type)
                 VALUES (?,?,'pending',?,?)",
            )?;
            let mut errors =
                tx.prepare("INSERT INTO task_errors(task_id,error_type,timestamp) VALUES (?,?,?)")?;
            for (index, (id, payload)) in planned.iter().enumerate() {
                let seq = i64::try_from(index)?;
                insert.execute(params![
                    id,
                    serde_json::to_string(payload)?,
                    seq,
                    task_type(payload)
                ])?;
                for (kind, count) in &counts {
                    for _ in 0..*count {
                        errors.execute(params![id, kind, now])?;
                    }
                }
            }
            Ok(SeedReport {
                inserted: planned.len(),
                dropped_chapters,
            })
        })
    }
}
