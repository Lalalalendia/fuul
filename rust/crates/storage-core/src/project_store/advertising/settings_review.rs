//! Query-only account-local pool snapshot and exact revision approval.
use super::{pool, settings::AdSettingsPatch};
use crate::{open_read_only, project_store::ProjectStore, Result};
use fuul_source_core::chapter_context::sha;
use serde_json::{json, Value};
use std::path::Path;

impl ProjectStore {
    pub fn review_ad_settings(&self, account: i64) -> Result<Value> {
        let settings = pool::account(&self.conn, account)?;
        let rows = self.account_ad_pool(account)?;
        if rows.len() > 10_000 {
            return Err("advertisement settings require a smaller account".into());
        }
        let fingerprint = sha(&json!(["FUUL_AD_SETTINGS_V1", settings, rows]).to_string());
        Ok(json!({"account":account,"fingerprint":fingerprint,"settings":settings,"projects":rows}))
    }

    pub fn save_reviewed_ad_settings(
        &mut self,
        account: i64,
        expected: &str,
        patch: &AdSettingsPatch,
    ) -> Result<Value> {
        let before = self.review_ad_settings(account)?;
        if before["fingerprint"] != expected || patch.projects.len() > 10_000 {
            return Err("advertisement settings changed; review again".into());
        }
        // The ordinary workspace caller owns the verified writer lease.
        self.save_ad_settings(account, patch)
    }
}

pub fn preview_ad_settings(db: &Path, account: i64) -> Result<Value> {
    let store = ProjectStore {
        conn: open_read_only(db)?,
    };
    let tx = store.conn.unchecked_transaction()?;
    let result = store.review_ad_settings(account)?;
    tx.commit()?;
    Ok(result)
}
