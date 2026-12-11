//! Append-only validated plan persistence, using the original schema.
use super::coverage::Coverage;
use crate::{
    project_store::base::{one, query, ProjectStore},
    Result,
};
use fuul_source_core::boosty::PlannedPost;
use rusqlite::{params, Connection, TransactionBehavior};
use serde_json::Value;
use std::collections::HashSet;

pub(super) fn level(
    conn: &Connection,
    account: i64,
    level: Option<i64>,
    access: &str,
) -> Result<()> {
    if !matches!(
        access,
        "public" | "subscribers" | "subscribers_or_once" | "once"
    ) {
        return Err("unsupported Boosty access mode".into());
    }
    if let Some(id) = level {
        let row = one(
            conn,
            "SELECT account_id,active FROM boosty_subscription_levels WHERE id=?",
            [id],
        )?;
        if row["account_id"] != account || row["active"] != 1 {
            return Err("inactive or foreign subscription level".into());
        }
    }
    if matches!(access, "subscribers" | "subscribers_or_once") && level.is_none() {
        return Err("subscription level required".into());
    }
    Ok(())
}
fn validate(conn: &Connection, project: i64, account: i64, post: &PlannedPost) -> Result<()> {
    if post.project_id != project
        || post.account_id != account
        || post.part_number <= 0
        || post.title.trim().is_empty()
        || post.chapters.is_empty()
    {
        return Err("invalid planned part scope".into());
    }
    let source = one(
        conn,
        "SELECT project_id FROM project_sources WHERE id=?",
        [post.project_source_id],
    )?;
    if source["project_id"] != project {
        return Err("part source belongs to another book".into());
    }
    level(conn, account, post.subscription_level_id, &post.access_mode)?;
    if post
        .chapters
        .iter()
        .any(|c| c.project_source_id != post.project_source_id || c.chapter_index <= 0)
        || post
            .chapters
            .windows(2)
            .any(|p| p[0].chapter_index.checked_add(1) != Some(p[1].chapter_index))
    {
        return Err("invalid part chapter sequence".into());
    }
    let body = post
        .chapters
        .iter()
        .map(|c| c.text.as_str())
        .collect::<Vec<_>>()
        .join("\n\n\n");
    if body != post.body_text
        || body.chars().count() != post.char_count
        || post.chapters[0].chapter_index != post.first_chapter_index
        || post.chapters.last().map(|c| c.chapter_index) != Some(post.last_chapter_index)
    {
        return Err("inconsistent part payload".into());
    }
    Ok(())
}
fn insert(conn: &Connection, post: &PlannedPost) -> Result<()> {
    conn.execute("INSERT INTO boosty_posts(project_id,account_id,project_source_id,part_number,title,
        first_chapter_index,last_chapter_index,body_text,char_count,scheduled_at,access_mode,subscription_level_id,status)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,'ready')",params![post.project_id,post.account_id,post.project_source_id,
        post.part_number,post.title,post.first_chapter_index,post.last_chapter_index,post.body_text,
        i64::try_from(post.char_count)?,post.scheduled_at,post.access_mode,post.subscription_level_id])?;
    let id = conn.last_insert_rowid();
    for (pos, chapter) in post.chapters.iter().enumerate() {
        conn.execute("INSERT INTO boosty_post_chapters(boosty_post_id,project_source_id,chapter_index,position,block_char_count)
            VALUES(?,?,?,?,?)",params![id,chapter.project_source_id,chapter.chapter_index,i64::try_from(pos+1)?,
                i64::try_from(chapter.char_count())?])?;
    }
    conn.execute(
        "INSERT INTO boosty_publish_events(boosty_post_id,event,details) VALUES(?,'planned',?)",
        params![id, format!("part={}", post.part_number)],
    )?;
    Ok(())
}
pub(super) fn merge_plan(
    conn: &Connection,
    project: i64,
    posts: &[PlannedPost],
    account: i64,
) -> Result<()> {
    if one(
        conn,
        "SELECT id FROM boosty_accounts WHERE id=?",
        [account],
    )?
    .is_null()
    {
        return Err("unknown Boosty account".into());
    }
    let mut coverage = Coverage::load(conn, project)?;
    let mut seen = HashSet::new();
    for post in posts {
        validate(conn, project, account, post)?;
        if !seen.insert(post.part_number) {
            return Err("duplicate part number".into());
        }
        if coverage.already(conn, post)? {
            continue;
        }
        coverage.admit(post)?;
        insert(conn, post)?;
    }
    Ok(())
}

impl ProjectStore {
    pub fn boosty_posts(&self, project: i64) -> Result<Vec<Value>> {
        query(
            &self.conn,
            "SELECT p.*,COALESCE(l.name,'') AS subscription_level_name FROM boosty_posts p
            LEFT JOIN boosty_subscription_levels l ON l.id=p.subscription_level_id
            WHERE p.project_id=? ORDER BY p.scheduled_at,p.project_id,p.part_number",
            [project],
        )
    }
    pub fn boosty_post(&self, id: i64) -> Result<Value> {
        one(
            &self.conn,
            "SELECT p.*,COALESCE(l.name,'') AS subscription_level_name FROM boosty_posts p
            LEFT JOIN boosty_subscription_levels l ON l.id=p.subscription_level_id WHERE p.id=?",
            [id],
        )
    }
    pub fn merge_boosty_plan(&mut self, project: i64, posts: &[PlannedPost]) -> Result<Vec<Value>> {
        let Some(first) = posts.first() else {
            return self.boosty_posts(project);
        };
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        merge_plan(&tx, project, posts, first.account_id)?;
        tx.commit()?;
        self.boosty_posts(project)
    }
}
