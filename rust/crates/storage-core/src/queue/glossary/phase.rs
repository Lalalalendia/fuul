//! Global discovery barrier and deterministic, bounded canonization batches.
use crate::Result;
use fuul_source_core::{
    chapter_context::sha, glossary_batch::merge_occurrences, glossary_discovery::source_key,
};
use rusqlite::{params, Connection};
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};

type Group = Vec<(Value, bool)>;

fn ready(conn: &Connection) -> Result<bool> {
    let mut stmt =
        conn.prepare("SELECT payload,status FROM tasks WHERE task_type='glossary_batch_task'")?;
    let mut rows = stmt.query([])?;
    while let Some(row) = rows.next()? {
        let payload: Value = serde_json::from_str(&row.get::<_, String>(0)?)?;
        let status: String = row.get(1)?;
        match payload[3]["phase"].as_str() {
            Some("canonization") => return Ok(false),
            Some("discovery") if matches!(status.as_str(), "pending" | "in_progress" | "held") => {
                return Ok(false)
            }
            _ => {}
        }
    }
    Ok(true)
}

fn grouped(conn: &Connection) -> Result<(Vec<Group>, usize)> {
    let mut stmt = conn.prepare(
        "SELECT d.normalized_original,d.partial,d.candidate_json
         FROM glossary_discovery_results d JOIN tasks t ON t.task_id=d.task_id
         ORDER BY t.sequence ASC,d.candidate_order ASC,d.id ASC",
    )?;
    let mut rows = stmt.query([])?;
    let mut groups: Vec<Group> = Vec::new();
    let mut positions = HashMap::new();
    let mut occurrences = 0;
    while let Some(row) = rows.next()? {
        let key: String = row.get(0)?;
        let partial: bool = row.get(1)?;
        let candidate: Value = serde_json::from_str(&row.get::<_, String>(2)?)?;
        if key.is_empty()
            || key != source_key(candidate["original"].as_str().ok_or("missing original")?)
        {
            return Err("invalid stored glossary evidence key".into());
        }
        let position = *positions.entry(key).or_insert_with(|| {
            groups.push(Vec::new());
            groups.len() - 1
        });
        groups[position].push((candidate, partial));
        occurrences += 1;
    }
    Ok((groups, occurrences))
}

fn chapters(candidates: &[Value]) -> Vec<String> {
    let mut seen = HashSet::new();
    let mut result = Vec::new();
    for candidate in candidates {
        let context = std::iter::once(candidate).chain(
            candidate["additional_evidence"]
                .as_array()
                .into_iter()
                .flatten(),
        );
        for item in context {
            if let Some(path) = item["chapter_path"].as_str().filter(|s| !s.is_empty()) {
                if seen.insert(path) {
                    result.push(path.to_owned());
                }
            }
        }
    }
    result
}

fn insert(conn: &Connection, unique: &[(Value, bool)], size: usize) -> Result<usize> {
    let sequence: f64 = conn.query_row(
        "SELECT COALESCE(MAX(sequence),-1)+1 FROM tasks",
        [],
        |row| row.get(0),
    )?;
    let mut count = 0;
    for batch in unique.chunks(size) {
        let candidates = batch.iter().map(|(row, _)| row.clone()).collect::<Vec<_>>();
        let payload = json!(["glossary_batch_task","",chapters(&candidates),{
            "phase":"canonization","candidates":candidates,"discovery_partial":batch.iter().any(|(_,partial)|*partial)
        }]);
        let id = format!(
            "glossary-canon:{}",
            sha(&json!([count, payload]).to_string())
        );
        conn.execute(
            "INSERT INTO tasks(task_id,payload,status,sequence,task_type) VALUES (?,?,'pending',?,'glossary_batch_task')",
            params![id,payload.to_string(),sequence+count as f64],
        )?;
        count += 1;
    }
    Ok(count)
}

pub(super) fn enqueue(conn: &Connection, batch_size: i64) -> Result<Value> {
    if !ready(conn)? {
        return Ok(json!({"ready":false,"tasks":0,"occurrences":0,"unique":0,"duplicates":0}));
    }
    let (groups, occurrences) = grouped(conn)?;
    let unique = groups
        .iter()
        .map(|group| merge_occurrences(group))
        .collect::<fuul_source_core::book_text::Result<Vec<_>>>()?;
    let size = if batch_size == 0 {
        50
    } else {
        batch_size.clamp(1, 500)
    } as usize;
    let tasks = insert(conn, &unique, size)?;
    let counts = unique
        .iter()
        .map(|(candidate, _)| {
            candidate["additional_evidence"]
                .as_array()
                .map_or(0, Vec::len)
        })
        .collect::<Vec<_>>();
    Ok(
        json!({"ready":true,"tasks":tasks,"occurrences":occurrences,"unique":unique.len(),
        "duplicates":occurrences-unique.len(),"multi_evidence_terms":counts.iter().filter(|n|**n>0).count(),
        "evidence_contexts":unique.len()+counts.iter().sum::<usize>()}),
    )
}
