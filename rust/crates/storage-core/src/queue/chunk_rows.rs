//! Non-destructive complete-set discovery. Legacy unbound Python chunks
//! are accepted only when a single exact index set exists per EPUB/chapter.
use crate::Result;
use rusqlite::Connection;
use serde_json::Value;
use std::collections::{BTreeMap, HashMap};

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ChunkRow {
    pub(super) id: String,
    pub(super) payload: Value,
    pub(super) status: String,
    pub(super) translated: Option<String>,
    pub(super) provider: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ChunkSet {
    pub(super) epub: String,
    pub(super) chapter: String,
    pub(super) parent: Option<String>,
    pub(super) rows: Vec<ChunkRow>,
}

impl ChunkSet {
    pub fn epub(&self) -> &str {
        &self.epub
    }
    pub fn chapter(&self) -> &str {
        &self.chapter
    }
    pub fn task_ids(&self) -> Vec<String> {
        self.rows.iter().map(|row| row.id.clone()).collect()
    }
    pub fn provider(&self) -> &str {
        let mut counts = HashMap::new();
        for row in &self.rows {
            *counts
                .entry(row.provider.as_deref().unwrap_or("gemini"))
                .or_insert(0usize) += 1;
        }
        // Deterministic tie break by first chunk index.
        self.rows
            .iter()
            .filter_map(|row| row.provider.as_deref())
            .max_by_key(|provider| {
                (
                    counts.get(provider).copied().unwrap_or(0),
                    std::cmp::Reverse(
                        self.rows
                            .iter()
                            .position(|row| row.provider.as_deref() == Some(*provider))
                            .unwrap_or(usize::MAX),
                    ),
                )
            })
            .unwrap_or("gemini")
    }
}

type Key = (String, String, Option<String>);

fn key(payload: &Value) -> Option<Key> {
    if payload[0] != "epub_chunk" || payload.as_array()?.len() < 8 {
        return None;
    }
    let epub = payload[1].as_str()?.to_owned();
    let chapter = payload[2].as_str()?.to_owned();
    let link = &payload[8]["_fuul_emergency"];
    let parent = if link.is_null() {
        None
    } else {
        Some(link["parent"].as_str()?.to_owned())
    };
    Some((epub, chapter, parent))
}

fn complete(key: Key, mut rows: Vec<ChunkRow>) -> Option<ChunkSet> {
    if rows.len() < 2 {
        return None;
    }
    rows.sort_by_key(|row| row.payload[4].as_u64().unwrap_or(u64::MAX));
    let first = &rows[0].payload;
    let count = u64::try_from(rows.len()).ok()?;
    if first[5].as_u64()? != count || !first[6].is_string() || !first[7].is_string() {
        return None;
    }
    for (index, row) in rows.iter().enumerate() {
        let p = &row.payload;
        if p[4].as_u64() != u64::try_from(index).ok()
            || p[5] != first[5]
            || p[6] != first[6]
            || p[7] != first[7]
            || p[8]["_fuul_emergency"] != first[8]["_fuul_emergency"]
            || row.status != "completed"
            || !p[3].is_string()
            || row.translated.as_ref().is_none_or(|s| s.trim().is_empty())
            || row.provider.as_ref().is_none_or(String::is_empty)
        {
            return None;
        }
    }
    Some(ChunkSet {
        epub: key.0,
        chapter: key.1,
        parent: key.2,
        rows,
    })
}

pub(super) fn ready(conn: &Connection) -> Result<Vec<ChunkSet>> {
    let mut statement = conn.prepare(
        "SELECT t.task_id,t.payload,t.status,c.translated_content,c.provider_id
         FROM tasks t LEFT JOIN chunk_results c ON c.task_id=t.task_id
         WHERE t.task_type='epub_chunk' ORDER BY t.sequence,t.task_id",
    )?;
    let mut rows = statement.query([])?;
    let mut groups: BTreeMap<Key, Vec<ChunkRow>> = BTreeMap::new();
    while let Some(row) = rows.next()? {
        let raw: String = row.get(1)?;
        let payload: Value = serde_json::from_str(&raw)?;
        let Some(key) = key(&payload) else { continue };
        groups.entry(key).or_default().push(ChunkRow {
            id: row.get(0)?,
            payload,
            status: row.get(2)?,
            translated: row.get(3)?,
            provider: row.get(4)?,
        });
    }
    Ok(groups
        .into_iter()
        .filter_map(|(key, rows)| complete(key, rows))
        .collect())
}
