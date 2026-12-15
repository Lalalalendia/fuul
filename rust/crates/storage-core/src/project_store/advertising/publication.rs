//! Approval of the account-local advertising pool and durable post-publication recovery.
use super::pool;
use crate::{
    project_store::base::{one, ProjectStore},
    Result,
};
use fuul_source_core::chapter_context::sha;
use rusqlite::{params, TransactionBehavior};
use serde::{Deserialize, Serialize};
use serde_json::json;

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Deserialize, Serialize)]
#[serde(default, deny_unknown_fields)]
pub struct AdOptions {
    pub free: bool,
    pub paid: bool,
}

impl AdOptions {
    pub fn enabled(self, paid: bool) -> bool {
        if paid {
            self.paid
        } else {
            self.free
        }
    }

    pub fn active(self) -> bool {
        self.free || self.paid
    }
}

#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize)]
pub struct AdApproval {
    pub options: AdOptions,
    pub pool_sha256: String,
    pub candidates: usize,
}

impl ProjectStore {
    pub fn review_publication_ads(
        &self,
        account: i64,
        owner: i64,
        options: AdOptions,
    ) -> Result<AdApproval> {
        if !options.active() {
            return Ok(AdApproval::default());
        }
        let project = one(
            &self.conn,
            "SELECT account_id FROM projects WHERE id=?",
            [owner],
        )?;
        if account <= 0 || owner <= 0 || project["account_id"] != account {
            return Err("advertisement owner is outside approved account".into());
        }
        let settings = pool::account(&self.conn, account)?;
        let rows = self.ad_candidates(account, owner)?;
        Ok(AdApproval {
            options,
            pool_sha256: sha(&json!([settings, rows]).to_string()),
            candidates: rows.len(),
        })
    }

    /// The chapter receipt already exists. This journal must never erase a
    /// previous confirmed mapping or release an uncertain browser mutation.
    pub fn mark_publication_ad_pending(
        &mut self,
        account: i64,
        owner: i64,
        chapter: i64,
    ) -> Result<()> {
        if account <= 0 || owner <= 0 || chapter <= 0 {
            return Err("invalid advertisement receipt identity".into());
        }
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let url: String = tx.query_row(
            "SELECT r.chapter_url FROM rulate_chapters r JOIN projects p ON p.id=r.project_id
             WHERE p.account_id=?1 AND p.id=?2 AND r.rulate_chapter_id=?3",
            params![account, owner, chapter],
            |row| row.get(0),
        )?;
        tx.execute(
            "INSERT INTO chapter_ads(owner_project_id,rulate_chapter_id,chapter_url,needs_regen,last_error)
             VALUES(?,?,?,1,'AD_POST_PUBLISH_PENDING')
             ON CONFLICT(owner_project_id,rulate_chapter_id) DO UPDATE SET needs_regen=1,
             last_error=CASE WHEN chapter_ads.last_error LIKE 'AD_WRITE_UNCERTAIN%' THEN chapter_ads.last_error
                 ELSE 'AD_POST_PUBLISH_PENDING' END,updated_at=CURRENT_TIMESTAMP",
            params![owner,chapter,url],
        )?;
        tx.commit()?;
        Ok(())
    }
}
