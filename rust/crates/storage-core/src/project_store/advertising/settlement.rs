//! Local placement journal. Preserve exact ordered mappings and invalidate stale results.
use super::{
    plan::{self, AdTask},
    pool,
};
use crate::{
    project_store::base::{one, ProjectStore},
    Result,
};
use rusqlite::{params, Connection, TransactionBehavior};

const UNCERTAIN: &str = "AD_WRITE_UNCERTAIN";

impl ProjectStore {
    /// Record the intent before the browser can append a fragment. Do not retry
    /// unknown remote outcomes without an explicit reconciliation.
    pub fn begin_ad_write(&mut self, task: &AdTask) -> Result<()> {
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        plan::check(&tx, task)?;
        let row = one(
            &tx,
            "SELECT last_error FROM chapter_ads WHERE owner_project_id=? AND rulate_chapter_id=?",
            params![task.owner, task.chapter],
        )?;
        if row["last_error"]
            .as_str()
            .unwrap_or("")
            .starts_with(UNCERTAIN)
        {
            return Err("previous advertisement write requires reconciliation".into());
        }
        tx.execute("INSERT INTO chapter_ads(owner_project_id,rulate_chapter_id,chapter_url,needs_regen,last_error)
            VALUES(?,?,?,1,?) ON CONFLICT(owner_project_id,rulate_chapter_id) DO UPDATE SET
            needs_regen=1,last_error=excluded.last_error,updated_at=CURRENT_TIMESTAMP",
            params![task.owner,task.chapter,task.url,UNCERTAIN])?;
        tx.commit()?;
        Ok(())
    }

    pub fn record_verified_ad(&mut self, task: &AdTask, action: &str) -> Result<i64> {
        if !matches!(action, "create" | "replace" | "unchanged") {
            return Err("invalid ad action".into());
        }
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let a = pool::account(&tx, task.account)?;
        let row=one(&tx,"SELECT p.account_id,p.rulate_book_id,r.chapter_url FROM projects p JOIN rulate_chapters r ON r.project_id=p.id
            WHERE p.id=? AND r.rulate_chapter_id=?",params![task.owner,task.chapter])?;
        if row["account_id"] != task.account
            || row["rulate_book_id"] != task.book
            || row["chapter_url"] != task.url
            || a["site_user_id"] != task.site_user
        {
            return Err("advertisement target no longer valid".into());
        }
        let existing=one(&tx,"SELECT id,last_error FROM chapter_ads WHERE owner_project_id=? AND rulate_chapter_id=?",
            params![task.owner,task.chapter])?;
        if existing["last_error"] != UNCERTAIN {
            return Err("missing advertisement write intent".into());
        }
        let id = existing["id"].as_i64().ok_or("missing ad journal ID")?;
        let (ids, stale) =
            verified_mapping(&tx, task, a["ads_settings_revision"] != task.revision)?;
        tx.execute("UPDATE chapter_ads SET ad_html=?,chapter_url=?,needs_regen=?,last_action=?,last_error='',
            updated_at=CURRENT_TIMESTAMP WHERE id=?",params![task.html,task.url,i64::from(stale),action,id])?;
        tx.execute(
            "DELETE FROM chapter_ad_projects WHERE chapter_ad_id=?",
            [id],
        )?;
        for (position, pid) in ids.into_iter().enumerate() {
            tx.execute("INSERT INTO chapter_ad_projects(chapter_ad_id,advertised_project_id,position) VALUES(?,?,?)",
                params![id,pid,position as i64])?;
        }
        tx.commit()?;
        Ok(id)
    }
}

fn verified_mapping(conn: &Connection, task: &AdTask, stale: bool) -> Result<(Vec<i64>, bool)> {
    let current = pool::projects(conn, task.account)?;
    let mut stale = stale;
    let mut ids = Vec::new();
    for item in &task.chosen {
        let pid = item["id"].as_i64().ok_or("missing advertised ID")?;
        if let Some(live) = current.iter().find(|r| r["id"] == pid) {
            if fuul_source_core::advertising::pool_reason(live, "all", 0, true).is_empty() {
                ids.push(pid);
            } else {
                stale = true;
            }
            let (_, normalized) =
                fuul_source_core::advertising::build(&[live.clone()], &task.url, 1)?;
            stale |= normalized.first() != Some(item);
        } else {
            stale = true;
        }
    }
    Ok((ids, stale))
}
