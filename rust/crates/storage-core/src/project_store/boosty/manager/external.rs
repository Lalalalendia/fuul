//! Historical external publications, explicitly linked or manually confirmed.
use super::{publication_state, unused_url};
use crate::{
    project_store::base::{changed, one, ProjectStore},
    Result,
};
use fuul_source_core::boosty::{canonical_url, normalize_schedule};
use rusqlite::{params, Connection, TransactionBehavior};
use serde_json::Value;

pub struct ExternalPost<'a> {
    pub project: i64,
    pub creator: &'a str,
    pub url: &'a str,
    pub title: &'a str,
    pub part: i64,
    pub first: i64,
    pub last: i64,
    pub confirmed: bool,
    pub state: &'a str,
    pub scheduled_at: &'a str,
    pub notes: &'a str,
}

fn validate(input: &ExternalPost<'_>) -> Result<(String, String)> {
    if input.project <= 0
        || input.part <= 0
        || input.first <= 0
        || input.last < input.first
        || input.last - input.first > 2_000
        || input.title.trim().is_empty()
        || input.creator.trim_matches('/').trim().is_empty()
    {
        return Err("invalid external Boosty part or chapter range".into());
    }
    publication_state(input.state)?;
    let url = canonical_url(input.url, input.creator.trim().trim_matches('/'))?;
    let schedule = normalize_schedule(input.scheduled_at)?;
    Ok((url, schedule))
}

fn unused_coverage(conn: &Connection, input: &ExternalPost<'_>) -> Result<()> {
    if one(conn, "SELECT id FROM projects WHERE id=?", [input.project])?.is_null() {
        return Err("unknown Boosty book".into());
    }
    let collision = one(conn,"SELECT id FROM boosty_posts WHERE project_id=?1 AND part_number=?2
        UNION ALL SELECT p.id FROM boosty_posts p JOIN boosty_post_chapters pc ON pc.boosty_post_id=p.id
            WHERE p.project_id=?1 AND pc.chapter_index BETWEEN ?3 AND ?4
        UNION ALL SELECT id FROM boosty_external_posts WHERE project_id=?1 AND
            (part_number=?2 OR (first_chapter_index<=?4 AND last_chapter_index>=?3)) LIMIT 1",
        params![input.project,input.part,input.first,input.last])?;
    if !collision.is_null() {
        return Err("external Boosty part or chapter range overlaps existing coverage".into());
    }
    Ok(())
}

impl ProjectStore {
    pub fn record_boosty_external_post(&mut self, input: &ExternalPost<'_>) -> Result<Value> {
        let (url, schedule) = validate(input)?;
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        unused_url(&tx, &url, 0)?;
        unused_coverage(&tx, input)?;
        let confirmation = if input.confirmed { "confirmed" } else { "linked" };
        tx.execute("INSERT INTO boosty_external_posts(project_id,creator_slug,title,part_number,
            first_chapter_index,last_chapter_index,remote_url,confirmation_status,publication_state,
            scheduled_at,notes,confirmed_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,CASE WHEN ? THEN CURRENT_TIMESTAMP ELSE '' END)",
            params![input.project,input.creator.trim().trim_matches('/'),input.title.trim(),input.part,
                input.first,input.last,url,confirmation,input.state,schedule,input.notes.trim(),input.confirmed])?;
        let row = one(&tx, "SELECT * FROM boosty_external_posts WHERE id=?", [tx.last_insert_rowid()])?;
        tx.commit()?;
        Ok(row)
    }

    pub fn confirm_boosty_external_post(&mut self, id: i64, reviewed: bool) -> Result<()> {
        if !reviewed {
            return Err("explicit external publication confirmation required".into());
        }
        changed(self.conn.execute("UPDATE boosty_external_posts SET confirmation_status='confirmed',
            confirmed_at=CURRENT_TIMESTAMP,updated_at=CURRENT_TIMESTAMP WHERE id=?",[id])?,
            "external Boosty post not found")
    }
}
