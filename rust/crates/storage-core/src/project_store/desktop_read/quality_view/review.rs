use super::super::super::base::{one, query};
use crate::Result;
use fuul_source_core::quality::run_project;
use rusqlite::Connection;
use serde_json::{json, Value};

const LIMIT_BYTES: i64 = 64 * 1024 * 1024;
const LIMIT_CHAPTERS: i64 = 20_000;
const LIMIT_FINDINGS: usize = 100_000;

struct SourceGroup {
    source: i64,
    chapters: Vec<Value>,
}

pub(super) struct Groups(Vec<SourceGroup>);

pub(super) fn read_groups(conn: &Connection, project: i64) -> Result<Groups> {
    let budget = one(
        conn,
        "SELECT COUNT(*) AS chapters,
            COALESCE(SUM(LENGTH(CAST(sc.translated_text AS BLOB))+
                         LENGTH(CAST(sc.chapter_title AS BLOB))),0) AS bytes
         FROM source_chapters sc JOIN project_sources ps ON ps.id=sc.project_source_id
         WHERE ps.project_id=? AND sc.translated_text_len>0",
        [project],
    )?;
    if budget["chapters"].as_i64().unwrap_or(i64::MAX) > LIMIT_CHAPTERS
        || budget["bytes"].as_i64().unwrap_or(i64::MAX) > LIMIT_BYTES
    {
        return Err("quick review exceeds candidate snapshot limit".into());
    }
    let rows = query(
        conn,
        "SELECT ps.id AS source,sc.chapter_index AS id,sc.chapter_index AS chapter_no,
                sc.chapter_title AS title,sc.translated_text AS body
         FROM source_chapters sc JOIN project_sources ps ON ps.id=sc.project_source_id
         WHERE ps.project_id=? AND sc.translated_text_len>0
         ORDER BY ps.is_primary DESC,ps.id ASC,sc.chapter_index ASC",
        [project],
    )?;
    let mut groups: Vec<SourceGroup> = Vec::new();
    for row in rows {
        let body = row["body"].as_str().unwrap_or("");
        if body
            .trim_matches(|c: char| c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c))
            .is_empty()
        {
            continue;
        }
        let source = row["source"].as_i64().ok_or("missing source identity")?;
        if groups.last().is_none_or(|group| group.source != source) {
            groups.push(SourceGroup {
                source,
                chapters: Vec::new(),
            });
        }
        groups.last_mut().unwrap().chapters.push(row);
    }
    Ok(Groups(groups))
}

pub(super) fn inspect(groups: Groups) -> Result<(usize, Vec<Value>)> {
    let mut findings = Vec::new();
    let mut checked = 0;
    for group in groups.0 {
        let result = run_project(&group.chapters, None, &Value::Null)?;
        for chapter in group.chapters {
            let id = chapter["id"].as_i64().ok_or("missing chapter identity")?;
            if id <= 0 {
                return Err("invalid chapter identity".into());
            }
            let qc = &result[id.to_string()];
            let issues = qc["issues"]
                .as_array()
                .ok_or("missing quick review result")?;
            for issue in issues {
                if findings.len() >= LIMIT_FINDINGS {
                    return Err("quick review exceeds candidate finding limit".into());
                }
                let code = issue["key"].as_str().unwrap_or("QC");
                let hit = issue["hit"].as_str().unwrap_or("").trim();
                findings.push(json!({
                    "layer":"quick","project_source_id":group.source,
                    "chapter_index":id,"chapter_title":chapter["title"],
                    "code":code,"severity":qc["severity"],
                    "message":if hit.is_empty(){code}else{hit},
                    "translation_excerpt":hit,"details":issue
                }));
            }
            checked += 1;
        }
    }
    Ok((checked, findings))
}
