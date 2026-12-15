//! Patch account pool settings atomically, retaining unrelated remote metadata.
mod patch;
mod review;
pub use review::preview_ad_settings;
use super::pool;
use crate::{project_store::base::ProjectStore, Result};
use rusqlite::{params, Connection, TransactionBehavior};
use serde_json::{json, Value};
use std::collections::HashSet;

#[derive(Default, serde::Deserialize)]
#[serde(default, deny_unknown_fields)]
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
        let (changed, titles, excluded, membership) =
            apply_patches(&tx, account, mode, minimum, &settings.projects)?;
        let pool_changed = mode != old_mode || (mode == "new" && minimum != old_min) || membership;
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

fn apply_patches(
    conn: &Connection,
    account: i64,
    mode: &str,
    minimum: i64,
    patches: &[Value],
) -> Result<(usize, Vec<i64>, Vec<i64>, bool)> {
    let mut pool_changed = false;
    let mut changed = 0usize;
    let mut titles = Vec::new();
    let mut excluded = Vec::new();
    let mut seen = HashSet::new();
    for change in patches {
        let id = change["id"]
            .as_i64()
            .filter(|n| *n > 0)
            .ok_or("invalid project patch ID")?;
        if !seen.insert(id) {
            return Err("duplicate project patch".into());
        }
        let delta = patch::apply(conn, account, id, change, mode, minimum)?;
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
    Ok((changed, titles, excluded, pool_changed))
}
