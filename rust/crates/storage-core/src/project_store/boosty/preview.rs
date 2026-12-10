//! Read-only ready local translation preview, with alternate-source fallback.
use super::plan::level;
use crate::{
    project_store::base::{one, query, ProjectStore},
    Result,
};
use fuul_source_core::boosty::{build_plan, PlanSettings, PlannedPost};
use rusqlite::params;
use serde_json::Value;
use std::collections::BTreeMap;

pub struct PreviewRequest {
    pub settings: PlanSettings,
    pub start: i64,
    pub end: Option<i64>,
}
impl ProjectStore {
    pub fn preview_boosty(&self, request: &PreviewRequest) -> Result<Vec<PlannedPost>> {
        let mut settings = request.settings.clone();
        let project = one(
            &self.conn,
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
            &self.conn,
            "SELECT id FROM boosty_accounts WHERE id=?",
            [settings.account_id],
        )?
        .is_null()
        {
            return Err("unknown Boosty account".into());
        }
        level(
            &self.conn,
            settings.account_id,
            settings.subscription_level_id,
            &settings.access_mode,
        )?;
        let sources=query(&self.conn,"SELECT ps.id FROM project_sources ps WHERE ps.project_id=?
            AND EXISTS(SELECT 1 FROM source_chapters sc WHERE sc.project_source_id=ps.id AND sc.chapter_index>=?
              AND sc.translation_status IN ('translated','edited') AND sc.translated_text_len>0)
            ORDER BY ps.is_primary DESC,ps.toc_count DESC,ps.id",params![settings.project_id,request.start])?;
        settings.project_source_id = sources
            .first()
            .and_then(|r| r["id"].as_i64())
            .ok_or("no local ready translation source")?;
        let mut ready = BTreeMap::<i64, Value>::new();
        for source in sources {
            let id = source["id"].as_i64().ok_or("invalid source")?;
            let rows=query(&self.conn,"SELECT chapter_index,chapter_title,translated_html,translated_text,
                translated_text_len,translation_status FROM source_chapters WHERE project_source_id=?
                AND chapter_index>=? AND translation_status IN ('translated','edited') AND translated_text_len>0
                ORDER BY chapter_index",params![id,request.start])?;
            for row in rows {
                let index = row["chapter_index"]
                    .as_i64()
                    .ok_or("invalid chapter index")?;
                if request.end.is_none_or(|end| index <= end) {
                    ready.entry(index).or_insert(row);
                }
            }
        }
        if ready.is_empty() || request.end.is_some() && !ready.contains_key(&request.start) {
            return Err("ready chapter range not found".into());
        }
        build_plan(&settings, &ready.into_values().collect::<Vec<_>>())
    }
}
