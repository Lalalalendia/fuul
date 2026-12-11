//! Manual reconciliation and local-only queue management.
mod external;
mod reads;

use crate::{
    project_store::base::{changed, one, ProjectStore},
    Result,
};
use fuul_source_core::boosty::{canonical_url, future_schedule};
use rusqlite::{params, Connection, TransactionBehavior};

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

fn publication_state(state: &str) -> Result<()> {
    if !matches!(state, "scheduled" | "published") {
        return Err("invalid Boosty publication state".into());
    }
    Ok(())
}

fn unused_url(conn: &Connection, url: &str, except: i64) -> Result<()> {
    let duplicate = one(
        conn,
        "SELECT id FROM boosty_posts WHERE remote_url=? COLLATE NOCASE AND id<>?
         UNION ALL SELECT id FROM boosty_external_posts WHERE remote_url=? COLLATE NOCASE LIMIT 1",
        params![url, except, url],
    )?;
    if !duplicate.is_null() {
        return Err("Boosty post URL already linked".into());
    }
    Ok(())
}

fn link_url(conn: &Connection, post: i64, raw: &str, confirmed: bool) -> Result<String> {
    let row = one(
        conn,
        "SELECT p.status,p.confirmation_method,a.creator_slug FROM boosty_posts p
         JOIN boosty_accounts a ON a.id=p.account_id WHERE p.id=?",
        [post],
    )?;
    if row["status"] == "uploading" {
        return Err("cannot change an active Boosty upload".into());
    }
    if matches!(
        row["confirmation_method"].as_str(),
        Some("browser" | "manual")
    ) && !confirmed
    {
        return Err("confirmed link requires explicit human confirmation to change".into());
    }
    let creator = row["creator_slug"]
        .as_str()
        .filter(|s| !s.is_empty())
        .ok_or("unknown Boosty post or creator")?;
    let url = canonical_url(raw, creator)?;
    unused_url(conn, &url, post)?;
    Ok(url)
}

impl ProjectStore {
    /// Local metadata only. The caller must explicitly confirm an observed post.
    /// The account comes from the existing plan, never the pasted URL.
    pub fn link_boosty_post(
        &mut self,
        post: i64,
        raw: &str,
        confirmed: bool,
        state: &str,
    ) -> Result<()> {
        publication_state(state)?;
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let url = link_url(&tx, post, raw, confirmed)?;
        let status = if confirmed { state } else { "uncertain" };
        let method = if confirmed { "manual" } else { "" };
        changed(
            tx.execute(
                "UPDATE boosty_posts SET remote_url=?,status=?,confirmation_method=?,
            confirmed_at=CASE WHEN ? THEN CURRENT_TIMESTAMP ELSE '' END,updated_at=CURRENT_TIMESTAMP
            WHERE id=? AND status<>'uploading'",
                params![url, status, method, confirmed, post],
            )?,
            "Boosty link update lost",
        )?;
        tx.execute(
            "INSERT INTO boosty_publish_events(boosty_post_id,event,details,remote_url)
            VALUES(?,'manual_link',?,?)",
            params![
                post,
                if confirmed {
                    "confirmed"
                } else {
                    "linked_unverified"
                },
                url
            ],
        )?;
        tx.commit()?;
        Ok(())
    }

    /// The worker's clock and calendar use the same local timezone.
    pub fn reschedule_boosty_post(&mut self, post: i64, when: &str, now: &str) -> Result<()> {
        let when = future_schedule(when, now)?;
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        changed(
            tx.execute(
                "UPDATE boosty_posts SET scheduled_at=?,updated_at=CURRENT_TIMESTAMP
            WHERE id=? AND status IN ('ready','failed') AND remote_url=''",
                params![when, post],
            )?,
            "only an unsent local Boosty part can be rescheduled",
        )?;
        tx.execute(
            "INSERT INTO boosty_publish_events(boosty_post_id,event,details)
            VALUES(?,'rescheduled',?)",
            params![post, when],
        )?;
        tx.commit()?;
        Ok(())
    }

    /// Never erase a journal with a prior upload claim, even after reviewed retry.
    pub fn delete_boosty_ready_post(&mut self, post: i64) -> Result<()> {
        changed(
            self.conn.execute(
                "DELETE FROM boosty_posts WHERE id=? AND status='ready'
            AND retry_count=0 AND remote_url='' AND NOT EXISTS(
                SELECT 1 FROM boosty_publish_events e WHERE e.boosty_post_id=boosty_posts.id
                AND e.event='uploading')",
                [post],
            )?,
            "only a never-attempted ready Boosty part can be deleted",
        )
    }
}

#[cfg(test)]
mod tests;
