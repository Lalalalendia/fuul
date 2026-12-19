//! Exact selected-source Boosty planning and append-only admission.
use super::plan::{level, merge_plan};
use crate::{
    open_read_only,
    project_store::base::{one, query, ProjectStore},
    Result,
};
use fuul_source_core::{
    boosty::{build_plan, future_schedule, AccessMode, PlanSettings, PlannedPost},
    chapter_context::sha,
};
use rusqlite::{params, Connection, TransactionBehavior};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::path::Path;

#[derive(Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct WorkspacePlan {
    pub creator: i64,
    pub source: i64,
    pub first: i64,
    pub last: i64,
    pub first_part: i64,
    pub first_publish_at: String,
    pub interval_days: i64,
    pub access_mode: String,
    pub level: Option<i64>,
    pub char_limit: usize,
    pub chapters_per_part: usize,
}

fn project_title(conn: &Connection, owner: i64, project: i64) -> Result<String> {
    let row = one(
        conn,
        "SELECT title_ru FROM projects WHERE id=? AND account_id=?",
        params![project, owner],
    )?;
    Ok(row["title_ru"]
        .as_str()
        .filter(|s| !s.trim().is_empty())
        .ok_or("Boosty project outside owner")?
        .to_owned())
}

fn next_part(conn: &Connection, project: i64) -> Result<i64> {
    let last: i64 = conn.query_row(
        "SELECT COALESCE(MAX(part_number),0) FROM (
         SELECT part_number FROM boosty_posts WHERE project_id=?1
         UNION ALL SELECT part_number FROM boosty_external_posts WHERE project_id=?1)",
        [project],
        |row| row.get(0),
    )?;
    last.max(0)
        .checked_add(1)
        .ok_or_else(|| "Boosty part number overflow".into())
}

pub fn options(db: &Path, owner: i64, project: i64) -> Result<Value> {
    let conn = open_read_only(db)?;
    let tx = conn.unchecked_transaction()?;
    let title = project_title(&tx, owner, project)?;
    let accounts = query(
        &tx,
        "SELECT id,creator_slug FROM boosty_accounts ORDER BY creator_slug,id LIMIT 257",
        [],
    )?;
    let levels = query(
        &tx,
        "SELECT id,account_id,name,price_text FROM boosty_subscription_levels
         WHERE active=1 ORDER BY account_id,sort_order,id LIMIT 1025",
        [],
    )?;
    if accounts.len() > 256 || levels.len() > 1024 {
        return Err("Boosty options exceed review budget".into());
    }
    let result = json!({"title":title,"accounts":accounts,"levels":levels,
        "next_part":next_part(&tx,project)?,"remote_requests":0});
    tx.commit()?;
    Ok(result)
}

fn validate_limits(request: &WorkspacePlan) -> Result<()> {
    if request.first <= 0
        || request.last < request.first
        || request.last - request.first >= 256
        || request.first_part <= 0
        || !(1..=365).contains(&request.interval_days)
        || !(1..=100_000).contains(&request.char_limit)
        || !(1..=256).contains(&request.chapters_per_part)
    {
        return Err("invalid Boosty chapter range or packing limits".into());
    }
    Ok(())
}

fn settings(
    conn: &Connection,
    owner: i64,
    project: i64,
    request: &WorkspacePlan,
    now: &str,
) -> Result<(PlanSettings, Value)> {
    validate_limits(request)?;
    let title = project_title(conn, owner, project)?;
    let source = one(
        conn,
        "SELECT id FROM project_sources WHERE id=? AND project_id=?",
        params![request.source, project],
    )?;
    if source.is_null() || request.source <= 0 {
        return Err("Boosty source outside project".into());
    }
    let creator = one(
        conn,
        "SELECT id,creator_slug FROM boosty_accounts WHERE id=?",
        [request.creator],
    )?;
    if creator.is_null() || request.creator <= 0 {
        return Err("unknown Boosty creator".into());
    }
    AccessMode::from_storage(&request.access_mode)?.validate_automatic(request.level)?;
    level(conn, request.creator, request.level, &request.access_mode)?;
    let subscription = if let Some(id) = request.level {
        one(
            conn,
            "SELECT id,name,price_text,remote_key,active FROM boosty_subscription_levels
             WHERE id=? AND account_id=?",
            params![id, request.creator],
        )?
    } else {
        Value::Null
    };
    let settings = PlanSettings {
        project_id: project,
        account_id: request.creator,
        project_source_id: request.source,
        book_title: title,
        first_part_number: request.first_part,
        first_publish_at: future_schedule(&request.first_publish_at, now)?,
        interval_days: request.interval_days,
        access_mode: request.access_mode.clone(),
        subscription_level_id: request.level,
        char_limit: request.char_limit,
        max_chapters_per_part: Some(request.chapters_per_part),
    };
    Ok((settings, json!({"creator":creator,"level":subscription})))
}

fn chapters(conn: &Connection, request: &WorkspacePlan) -> Result<Vec<Value>> {
    let range = params![request.source, request.first, request.last];
    let (count, bytes, largest): (i64, i64, i64) = conn.query_row(
        "SELECT COUNT(*),COALESCE(SUM(length(CAST(translated_text AS BLOB))+
           length(CAST(translated_html AS BLOB))),0),
           COALESCE(MAX(length(CAST(translated_text AS BLOB))+
           length(CAST(translated_html AS BLOB))),0)
         FROM source_chapters WHERE project_source_id=? AND chapter_index BETWEEN ? AND ?
         AND translation_status IN ('translated','edited') AND translated_text_len>0",
        range,
        |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
    )?;
    if count != request.last - request.first + 1
        || largest > 2 * 1024 * 1024
        || bytes > 32 * 1024 * 1024
    {
        return Err("missing, stale or oversized Boosty translation".into());
    }
    query(
        conn,
        "SELECT chapter_index,chapter_title,translated_text,translated_html,
         translation_source_hash,translation_revision_id,translation_status
         FROM source_chapters WHERE project_source_id=? AND chapter_index BETWEEN ? AND ?
         ORDER BY chapter_index",
        params![request.source, request.first, request.last],
    )
}

fn conflicts(
    conn: &Connection,
    project: i64,
    request: &WorkspacePlan,
    last_part: i64,
) -> Result<()> {
    let overlap: bool = conn.query_row(
        "SELECT EXISTS(SELECT 1 FROM (
            SELECT part_number,first_chapter_index,last_chapter_index FROM boosty_posts WHERE project_id=?1
            UNION ALL SELECT part_number,first_chapter_index,last_chapter_index FROM boosty_external_posts
            WHERE project_id=?1)
          WHERE part_number BETWEEN ?2 AND ?3
          OR (first_chapter_index<=?4 AND last_chapter_index>=?5))
          OR EXISTS(SELECT 1 FROM boosty_post_chapters pc JOIN boosty_posts p
             ON p.id=pc.boosty_post_id WHERE p.project_id=?1
             AND pc.chapter_index BETWEEN ?5 AND ?4)",
        params![project, request.first_part, last_part, request.last, request.first],
        |r| r.get(0),
    )?;
    if overlap {
        return Err("Boosty part number or chapter range already covered".into());
    }
    Ok(())
}

fn prepare(
    conn: &Connection,
    owner: i64,
    project: i64,
    request: &WorkspacePlan,
    now: &str,
) -> Result<(Vec<PlannedPost>, Value)> {
    let (settings, identity) = settings(conn, owner, project, request, now)?;
    let rows = chapters(conn, request)?;
    let posts = build_plan(&settings, &rows)?;
    let last = posts.last().ok_or("empty Boosty plan")?.part_number;
    conflicts(conn, project, request, last)?;
    let items: Vec<_> = posts
        .iter()
        .map(|p| {
            json!({"part":p.part_number,"title":p.title,"first":p.first_chapter_index,
                "last":p.last_chapter_index,"chars":p.char_count,"scheduled_at":p.scheduled_at,
                "body_sha256":sha(&p.body_text)})
        })
        .collect();
    let fingerprint = sha(&json!([
        "FUUL_BOOSTY_WORKSPACE_PLAN_V1",
        owner,
        project,
        request,
        identity,
        rows,
        items
    ])
    .to_string());
    let review = json!({"status":"BOOSTY_PLAN_REVIEW","fingerprint":fingerprint,
        "owner":owner,"project":project,"selection":request,
        "creator":identity["creator"],"level_name":identity["level"]["name"],
        "level_price":identity["level"]["price_text"],
        "items":items,"remote_requests":0,"production_authority":false});
    Ok((posts, review))
}

pub fn preview(
    db: &Path,
    owner: i64,
    project: i64,
    request: &WorkspacePlan,
    now: &str,
) -> Result<Value> {
    let conn = open_read_only(db)?;
    let tx = conn.unchecked_transaction()?;
    let (_, review) = prepare(&tx, owner, project, request, now)?;
    tx.commit()?;
    Ok(review)
}

impl ProjectStore {
    pub(in crate::project_store) fn save_workspace_boosty(
        &mut self,
        owner: i64,
        project: i64,
        request: &WorkspacePlan,
        now: &str,
        expected: &str,
    ) -> Result<Value> {
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let (posts, review) = prepare(&tx, owner, project, request, now)?;
        if review["fingerprint"] != expected {
            return Err("Boosty plan changed since preview".into());
        }
        merge_plan(&tx, project, &posts, request.creator)?;
        tx.commit()?;
        Ok(
            json!({"status":"BOOSTY_PLAN_SAVED","fingerprint":expected,"saved":posts.len(),
            "remote_requests":0,"production_authority":false}),
        )
    }
}
