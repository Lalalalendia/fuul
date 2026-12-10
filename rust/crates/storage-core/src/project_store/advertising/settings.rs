//! Patch account pool settings atomically, retaining unrelated remote metadata.
mod patch;
use super::pool;
use crate::{project_store::base::ProjectStore, Result};
use rusqlite::{params, TransactionBehavior};
use serde_json::{json, Value};
use std::collections::HashSet;

#[derive(Default)]
pub struct AdSettingsPatch {
    pub mode: Option<String>,
    pub minimum: Option<i64>,
    pub projects: Vec<Value>,
}

impl ProjectStore {
    pub fn save_ad_settings(&mut self, account: i64, settings: &AdSettingsPatch) -> Result<Value> {
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let before = pool::account(&tx, account)?;
        let old_mode = before["ads_pool_mode"]
            .as_str()
            .ok_or("missing pool mode")?;
        let old_min = before["ads_new_min_book_id"]
            .as_i64()
            .ok_or("missing pool threshold")?;
        let mode = settings.mode.as_deref().unwrap_or(old_mode);
        let minimum = settings.minimum.unwrap_or(old_min);
        if !matches!(mode, "all" | "new") || !(0..=2_147_483_647).contains(&minimum) {
            return Err("invalid advertising pool settings".into());
        }
        let mut pool_changed = mode != old_mode || (mode == "new" && minimum != old_min);
        let mut changed = 0usize;
        let mut titles = Vec::new();
        let mut excluded = Vec::new();
        let mut seen = HashSet::new();
        for change in &settings.projects {
            let id = change["id"]
                .as_i64()
                .filter(|n| *n > 0)
                .ok_or("invalid project patch ID")?;
            if !seen.insert(id) {
                return Err("duplicate project patch".into());
            }
            let delta = patch::apply(&tx, account, id, change, mode, minimum)?;
            if delta.changed {
                changed += 1;
            }
            if delta.title {
                titles.push(id);
            }
            if delta.excluded {
                excluded.push(id);
            }
            pool_changed |= delta.membership;
        }
        if changed > 0 || mode != old_mode || minimum != old_min {
            tx.execute("UPDATE rulate_accounts SET ads_pool_mode=?,ads_new_min_book_id=?,
                ads_settings_revision=ads_settings_revision+1,updated_at=CURRENT_TIMESTAMP WHERE id=?",
                params![mode,minimum,account])?;
        }
        let marked = patch::invalidate(&tx, account, pool_changed, &titles, &excluded)?;
        tx.commit()?;
        Ok(json!({"changed_projects":changed,"marked_regen":marked}))
    }
}
