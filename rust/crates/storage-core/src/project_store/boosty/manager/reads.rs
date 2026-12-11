//! Manager header reads deliberately exclude multi-megabyte chapter bodies.
use crate::{
    project_store::base::{query, ProjectStore},
    Result,
};
use fuul_source_core::boosty::future_schedule;
use rusqlite::params;
use serde_json::Value;
use std::collections::BTreeSet;

fn check_schedule(row: &Value, id: i64, now: &str) -> Result<()> {
    let date = row["scheduled_at"].as_str().unwrap_or("");
    if future_schedule(date, now).ok().as_deref() != Some(date) {
        return Err(
            format!("Boosty post #{id} needs a new, future minute-precision schedule").into(),
        );
    }
    Ok(())
}

impl ProjectStore {
    /// All selected IDs must be ready, unlinked and in the explicit scope.
    /// No implicit inclusion of additional ready posts or text payload reads.
    /// The caller must still acquire the per-post transactional claim.
    pub fn select_boosty_queue(&self, project: i64, account: i64, ids: &[i64]) -> Result<Vec<i64>> {
        self.select_queue(project, account, ids, None)
    }

    /// Check every selected schedule before starting the browser or claiming
    /// the first item. The per-item protocol must still revalidate its date.
    pub fn select_boosty_queue_at(
        &self,
        project: i64,
        account: i64,
        ids: &[i64],
        now: &str,
    ) -> Result<Vec<i64>> {
        self.select_queue(project, account, ids, Some(now))
    }

    fn select_queue(
        &self,
        project: i64,
        account: i64,
        ids: &[i64],
        now: Option<&str>,
    ) -> Result<Vec<i64>> {
        self.require_boosty_book_account(project, account)?;
        let mut pending = ids.iter().copied().collect::<BTreeSet<_>>();
        if pending.is_empty()
            || pending.len() != ids.len()
            || pending.contains(&0)
            || pending.first().is_some_and(|n| *n < 0)
        {
            return Err("invalid or duplicate Boosty queue selection".into());
        }
        let rows = query(
            &self.conn,
            "SELECT id,status,remote_url,scheduled_at FROM boosty_posts
             WHERE project_id=? AND account_id=? ORDER BY scheduled_at,part_number,id",
            params![project, account],
        )?;
        let mut selected = Vec::with_capacity(ids.len());
        for row in rows {
            let id = row["id"].as_i64().ok_or("invalid Boosty post ID")?;
            if !pending.remove(&id) {
                continue;
            }
            if row["status"] != "ready" || row["remote_url"] != "" {
                return Err("selected Boosty post is not ready and unlinked".into());
            }
            if let Some(now) = now {
                check_schedule(&row, id, now)?;
            }
            selected.push(id);
        }
        if !pending.is_empty() {
            return Err("selected Boosty post is missing or outside scope".into());
        }
        Ok(selected)
    }

    pub fn boosty_post_headers(&self, project: i64, account: Option<i64>) -> Result<Vec<Value>> {
        query(&self.conn,"SELECT p.id,p.project_id,p.account_id,p.part_number,p.title,
            p.first_chapter_index,p.last_chapter_index,p.char_count,p.scheduled_at,p.access_mode,
            p.subscription_level_id,p.status,p.remote_url,p.last_error,p.confirmation_method,
            p.confirmed_at,COALESCE(l.name,'') AS subscription_level_name
            FROM boosty_posts p LEFT JOIN boosty_subscription_levels l ON l.id=p.subscription_level_id
            WHERE p.project_id=?1 AND (?2 IS NULL OR p.account_id=?2)
            ORDER BY p.part_number,p.id",params![project,account])
    }

    pub fn boosty_external_posts(&self, project: i64, account: Option<i64>) -> Result<Vec<Value>> {
        query(&self.conn,"SELECT * FROM boosty_external_posts WHERE project_id=?1
            AND (?2 IS NULL OR lower(creator_slug)=(SELECT lower(creator_slug) FROM boosty_accounts WHERE id=?2))
            ORDER BY part_number,id",params![project,account])
    }
}
