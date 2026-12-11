//! Read-only preview over local ready translations and collected Rulate text.
use super::plan::level;
use crate::{
    project_store::base::{one, query, ProjectStore},
    Result,
};
use fuul_source_core::boosty::{build_plan, rulate_ready_chapters, PlanSettings, PlannedPost};
use rusqlite::{params, Connection};
use serde_json::Value;
use std::collections::BTreeMap;

pub struct PreviewRequest {
    pub settings: PlanSettings,
    pub start: i64,
    pub end: Option<i64>,
}

fn preview_settings(conn: &Connection, request: &PreviewRequest) -> Result<PlanSettings> {
    let mut settings = request.settings.clone();
    let project = one(
        conn,
        "SELECT title_ru FROM projects WHERE id=?",
        [settings.project_id],
    )?;
    settings.book_title = project["title_ru"]
        .as_str()
        .filter(|s| !s.trim().is_empty())
        .ok_or("unknown book")?
        .to_owned();
    if request.start <= 0 || request.end.is_some_and(|n| n < request.start) {
        return Err("invalid chapter range".into());
    }
    if one(
        conn,
        "SELECT id FROM boosty_accounts WHERE id=?",
        [settings.account_id],
    )?
    .is_null()
    {
        return Err("unknown Boosty account".into());
    }
    level(
        conn,
        settings.account_id,
        settings.subscription_level_id,
        &settings.access_mode,
    )?;
    let source=one(conn,"SELECT ps.id FROM project_sources ps WHERE ps.project_id=?
        AND EXISTS(SELECT 1 FROM source_chapters sc WHERE sc.project_source_id=ps.id AND sc.chapter_index>=?
          AND sc.translation_status IN ('translated','edited') AND sc.translated_text_len>0)
        ORDER BY ps.is_primary DESC,ps.toc_count DESC,ps.id LIMIT 1",params![settings.project_id,request.start])?;
    // The original uses zero for a snapshot-only read-only preview. A
    // persistent source is registered only during explicit save.
    settings.project_source_id = source["id"].as_i64().unwrap_or(0);
    Ok(settings)
}

fn ready_local(conn: &Connection, source: i64, start: i64) -> Result<Vec<Value>> {
    query(conn,"SELECT chapter_index,chapter_title,translated_html,translated_text,
        translated_text_len,translation_status FROM source_chapters WHERE project_source_id=?
        AND chapter_index>=? AND translation_status IN ('translated','edited') AND translated_text_len>0
        ORDER BY chapter_index",params![source,start])
}

fn merge_rows(ready: &mut BTreeMap<i64, Value>, rows: Vec<Value>, replace: bool) -> Result<()> {
    for row in rows {
        let index = row["chapter_index"]
            .as_i64()
            .ok_or("invalid chapter index")?;
        if replace {
            ready.insert(index, row);
        } else {
            ready.entry(index).or_insert(row);
        }
    }
    Ok(())
}

fn preview_rows(conn: &Connection, request: &PreviewRequest, source: i64) -> Result<Vec<Value>> {
    let project = request.settings.project_id;
    let snapshot=query(conn,"SELECT rulate_chapter_id,chapter_number,toc_order,chapter_title,chapter_html
        FROM rulate_chapters WHERE project_id=? AND text_len>0 AND TRIM(chapter_html)<>'' ORDER BY toc_order,id",[project])?;
    let mut ready = BTreeMap::new();
    merge_rows(
        &mut ready,
        rulate_ready_chapters(&snapshot, request.start)?,
        false,
    )?;
    let sources = query(
        conn,
        "SELECT id FROM project_sources WHERE project_id=? AND id<>?
        ORDER BY toc_count DESC,is_primary DESC,id",
        params![project, source],
    )?;
    // Match the frozen Python service's actual precedence: selected local
    // source > cached Rulate > alternate local sources in list order.
    for row in sources {
        let id = row["id"].as_i64().ok_or("invalid source")?;
        merge_rows(&mut ready, ready_local(conn, id, request.start)?, false)?;
    }
    if source > 0 {
        merge_rows(&mut ready, ready_local(conn, source, request.start)?, true)?;
    }
    if let Some(end) = request.end {
        ready.retain(|index, _| *index <= end);
        if !ready.contains_key(&request.start) {
            return Err("initial ready chapter not found".into());
        }
    }
    if ready.is_empty() {
        return Err("no ready Russian text; collect Rulate text or import translated file".into());
    }
    Ok(ready.into_values().collect())
}

impl ProjectStore {
    pub fn preview_boosty(&self, request: &PreviewRequest) -> Result<Vec<PlannedPost>> {
        let tx = self.conn.unchecked_transaction()?;
        let settings = preview_settings(&tx, request)?;
        let rows = preview_rows(&tx, request, settings.project_source_id)?;
        let posts = build_plan(&settings, &rows)?;
        tx.commit()?;
        Ok(posts)
    }
}

#[cfg(test)]
mod tests;
