//! Whole-chapter packing and local calendar cadence. No remote side effects.
use super::block::{build_block, ChapterBlock};
use crate::book_text::{trim, Result};
use chrono::{NaiveDateTime, TimeDelta};
use serde::{Deserialize, Serialize};
use serde_json::Value;

#[derive(Clone, Debug, Deserialize)]
pub struct PlanSettings {
    pub project_id: i64,
    pub account_id: i64,
    pub project_source_id: i64,
    pub book_title: String,
    pub first_part_number: i64,
    pub first_publish_at: String,
    pub interval_days: i64,
    pub access_mode: String,
    pub subscription_level_id: Option<i64>,
    pub char_limit: usize,
    pub max_chapters_per_part: Option<usize>,
}

#[derive(Clone, Debug, Serialize)]
pub struct PlannedPost {
    pub project_id: i64,
    pub account_id: i64,
    pub project_source_id: i64,
    pub part_number: i64,
    pub title: String,
    pub first_chapter_index: i64,
    pub last_chapter_index: i64,
    pub body_text: String,
    pub char_count: usize,
    pub scheduled_at: String,
    pub access_mode: String,
    pub subscription_level_id: Option<i64>,
    pub chapters: Vec<ChapterBlock>,
}

fn pack(rows: &[Value], settings: &PlanSettings) -> Result<Vec<Vec<ChapterBlock>>> {
    if settings.char_limit == 0 || settings.max_chapters_per_part == Some(0) {
        return Err("invalid Boosty packing limits".into());
    }
    let mut blocks = rows
        .iter()
        .map(|r| build_block(r, settings.project_source_id))
        .collect::<Result<Vec<_>>>()?;
    blocks.sort_by_key(|r| r.chapter_index);
    if blocks
        .windows(2)
        .any(|p| p[0].chapter_index.checked_add(1) != Some(p[1].chapter_index))
    {
        return Err("chapter range contains duplicate or missing indexes".into());
    }
    let mut packed = Vec::new();
    let mut current = Vec::new();
    let mut size = 0usize;
    for block in blocks {
        let n = block.char_count();
        if n > settings.char_limit {
            return Err("whole chapter exceeds post limit".into());
        }
        let added = n
            .checked_add(3 * usize::from(!current.is_empty()))
            .ok_or("post size overflow")?;
        if !current.is_empty()
            && (size
                .checked_add(added)
                .is_none_or(|v| v > settings.char_limit)
                || settings
                    .max_chapters_per_part
                    .is_some_and(|max| current.len() >= max))
        {
            packed.push(std::mem::take(&mut current));
            size = 0;
        }
        size = size
            .checked_add(n + 3 * usize::from(!current.is_empty()))
            .ok_or("post size overflow")?;
        current.push(block);
    }
    if !current.is_empty() {
        packed.push(current);
    }
    Ok(packed)
}

pub fn build_plan(settings: &PlanSettings, rows: &[Value]) -> Result<Vec<PlannedPost>> {
    if trim(&settings.book_title).is_empty()
        || settings.first_part_number <= 0
        || settings.interval_days <= 0
    {
        return Err("invalid Boosty plan settings".into());
    }
    let first = NaiveDateTime::parse_from_str(&settings.first_publish_at, "%Y-%m-%dT%H:%M")
        .or_else(|_| {
            NaiveDateTime::parse_from_str(&settings.first_publish_at, "%Y-%m-%dT%H:%M:%S")
        })?;
    let packed = pack(rows, settings)?;
    let mut posts = Vec::new();
    for (offset, chapters) in packed.into_iter().enumerate() {
        let offset = i64::try_from(offset)?;
        let part = settings
            .first_part_number
            .checked_add(offset)
            .ok_or("part overflow")?;
        let days = settings
            .interval_days
            .checked_mul(offset)
            .ok_or("schedule overflow")?;
        let date = first
            .checked_add_signed(TimeDelta::try_days(days).ok_or("schedule overflow")?)
            .filter(|v| v.format("%Y").to_string().len() == 4)
            .ok_or("schedule overflow")?;
        let body = chapters
            .iter()
            .map(|c| c.text.as_str())
            .collect::<Vec<_>>()
            .join("\n\n\n");
        posts.push(PlannedPost {
            project_id: settings.project_id,
            account_id: settings.account_id,
            project_source_id: settings.project_source_id,
            part_number: part,
            title: format!("{}({part})", trim(&settings.book_title)),
            first_chapter_index: chapters[0].chapter_index,
            last_chapter_index: chapters.last().unwrap().chapter_index,
            char_count: body.chars().count(),
            body_text: body,
            scheduled_at: date.format("%Y-%m-%dT%H:%M").to_string(),
            access_mode: if settings.access_mode.is_empty() {
                "subscribers".into()
            } else {
                settings.access_mode.clone()
            },
            subscription_level_id: settings.subscription_level_id.filter(|n| *n != 0),
            chapters,
        });
    }
    Ok(posts)
}
