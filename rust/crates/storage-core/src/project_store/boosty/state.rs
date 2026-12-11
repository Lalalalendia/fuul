//! Compare-and-set upload state and durable publication events.
//! A crash after claim is uncertain, never an automatic retry.
mod transitions;
use super::plan::level;
use crate::{
    project_store::base::{changed, one, ProjectStore},
    Result,
};
use fuul_source_core::boosty::{canonical_url, AccessMode};
use rusqlite::{params, Connection, TransactionBehavior};
use serde_json::Value;

#[derive(Clone, Debug)]
pub struct Claim {
    row: Value,
    slug: String,
    account: i64,
    event: i64,
}
impl Claim {
    pub fn row(&self) -> &Value {
        &self.row
    }
    pub fn creator(&self) -> &str {
        &self.slug
    }
    pub fn account(&self) -> i64 {
        self.account
    }
}
pub enum Outcome<'a> {
    CancelledBeforeClick,
    FailedBeforeClick(&'a str),
    Uncertain(&'a str),
    Confirmed { url: &'a str, scheduled: bool },
}
impl ProjectStore {
    pub fn claim_boosty_post(&mut self, id: i64, account: i64) -> Result<Claim> {
        self.claim_boosty(id, None, account)
    }

    pub fn claim_boosty_post_for_project(
        &mut self,
        id: i64,
        project: i64,
        account: i64,
    ) -> Result<Claim> {
        if project <= 0 {
            return Err("invalid Boosty project scope".into());
        }
        self.claim_boosty(id, Some(project), account)
    }

    fn claim_boosty(&mut self, id: i64, project: Option<i64>, account: i64) -> Result<Claim> {
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let row = one(
            &tx,
            "SELECT p.*,COALESCE(l.name,'') AS subscription_level_name FROM boosty_posts p
            LEFT JOIN boosty_subscription_levels l ON l.id=p.subscription_level_id WHERE p.id=?",
            [id],
        )?;
        if project.is_some_and(|p| row["project_id"] != p)
            || row["account_id"] != account
            || row["status"] != "ready"
            || row["remote_url"] != ""
        {
            return Err("Boosty post not eligible for upload".into());
        }
        let creator = one(
            &tx,
            "SELECT creator_slug FROM boosty_accounts WHERE id=?",
            [account],
        )?;
        let slug = creator["creator_slug"]
            .as_str()
            .filter(|s| !s.is_empty())
            .ok_or("unknown Boosty creator")?
            .to_owned();
        let access = row["access_mode"].as_str().unwrap_or("");
        let level_id = row["subscription_level_id"].as_i64();
        AccessMode::from_storage(access)?.validate_automatic(level_id)?;
        level(&tx, account, level_id, access)?;
        changed(tx.execute("UPDATE boosty_posts SET status='uploading',last_error='',updated_at=CURRENT_TIMESTAMP
            WHERE id=? AND status='ready' AND remote_url=''",[id])?,"claim lost")?;
        tx.execute("INSERT INTO boosty_publish_events(boosty_post_id,event,details) VALUES(?,'uploading','')",[id])?;
        let event = tx.last_insert_rowid();
        tx.commit()?;
        Ok(Claim {
            row,
            slug,
            account,
            event,
        })
    }
    pub fn finish_boosty_post(&mut self, claim: &Claim, outcome: Outcome<'_>) -> Result<()> {
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let id = claim.row["id"].as_i64().ok_or("invalid claimed post")?;
        validate_claim(&tx, id, claim)?;
        let (status, error, url, method, retry) = match outcome {
            Outcome::CancelledBeforeClick => ("ready", "", String::new(), "", 0),
            Outcome::FailedBeforeClick(e) => ("failed", e, String::new(), "", 1),
            Outcome::Uncertain(e) => ("uncertain", e, String::new(), "", 0),
            Outcome::Confirmed { url, scheduled } => (
                if scheduled { "scheduled" } else { "published" },
                "",
                canonical_url(url, &claim.slug)?,
                "browser",
                0,
            ),
        };
        if !url.is_empty()
            && !one(
                &tx,
                "SELECT id FROM boosty_posts WHERE remote_url=? COLLATE NOCASE AND id<>?",
                params![url, id],
            )?
            .is_null()
        {
            return Err("remote Boosty post already linked".into());
        }
        if !url.is_empty()
            && !one(
                &tx,
                "SELECT id FROM boosty_external_posts WHERE remote_url=? COLLATE NOCASE",
                [&url],
            )?
            .is_null()
        {
            return Err("remote Boosty post already linked externally".into());
        }
        transitions::finish(&tx, id, status, error, &url, method, retry)?;
        tx.commit()?;
        Ok(())
    }
}

fn validate_claim(conn: &Connection, id: i64, claim: &Claim) -> Result<()> {
    let actual = one(
        conn,
        "SELECT status,account_id,remote_url FROM boosty_posts WHERE id=?",
        [id],
    )?;
    let latest=one(conn,"SELECT id,event FROM boosty_publish_events WHERE boosty_post_id=? ORDER BY id DESC LIMIT 1",[id])?;
    if actual["account_id"] != claim.account
        || actual["status"] != "uploading"
        || actual["remote_url"] != ""
        || latest["id"] != claim.event
        || latest["event"] != "uploading"
    {
        return Err("stale Boosty upload claim".into());
    }
    Ok(())
}
