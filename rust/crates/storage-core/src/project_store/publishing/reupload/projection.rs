//! Linked source parts are ordered by source and chapter, not remote chapter title.
use crate::{
    project_store::base::{clean, query},
    Result,
};
use fuul_source_core::{chapter_context::sha, publish_text};
use rusqlite::{params, Connection};
use serde_json::{json, Value};

pub(super) fn parts(conn: &Connection, project: i64, remote: i64) -> Result<Vec<Value>> {
    let rows = query(conn,
        "SELECT sc.* FROM source_rulate_links l
         JOIN source_chapters sc ON sc.project_source_id=l.project_source_id AND sc.chapter_index=l.source_chapter_index
         JOIN project_sources ps ON ps.id=sc.project_source_id AND ps.project_id=l.project_id
         WHERE l.project_id=? AND l.rulate_chapter_id=?
         ORDER BY sc.project_source_id,sc.chapter_index",params![project,remote])?;
    if !rows.is_empty() {
        return Ok(rows);
    }
    query(conn,
        "SELECT sc.* FROM source_chapters sc JOIN project_sources ps ON ps.id=sc.project_source_id
         WHERE ps.project_id=? AND sc.rulate_chapter_id=? ORDER BY sc.project_source_id,sc.chapter_index",
        params![project,remote])
}

pub(super) fn linked(parts: &[Value]) -> Result<(String, String)> {
    let mut title = String::new();
    let mut body = Vec::new();
    for row in parts {
        if !matches!(
            row["translation_status"].as_str(),
            Some("translated" | "edited")
        ) || clean(row["translated_text"].as_str().unwrap_or("")).is_empty()
        {
            return Err("linked source chapter translation is not ready".into());
        }
        if row["publish_status"] == "publishing" {
            return Err("linked source chapter has an active publication".into());
        }
        let item = publish_text::prepare(row)?;
        if title.is_empty() {
            title = clean(item["title"].as_str().unwrap_or("")).to_owned();
        }
        let html = clean(item["html"].as_str().unwrap_or(""));
        if !html.is_empty() {
            body.push(html.to_owned());
        }
    }
    if title.is_empty() || body.is_empty() {
        return Err("no ready linked translation".into());
    }
    Ok((title, body.join("\n\n")))
}

pub(super) fn intent(remote: &Value, parts: &[Value], title: &str, html: &str) -> String {
    format!(
        "RULATE_REUPLOAD_UNCERTAIN:{}",
        sha(&json!([remote, parts, title, html]).to_string())
    )
}
