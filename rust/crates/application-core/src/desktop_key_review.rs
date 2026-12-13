//! Read-only local key availability; never construct a provider client or reserve quota.
use crate::{
    key_admission::{usable, valid_key, wall_time},
    quota::Budget,
};
use fuul_provider_core::catalog::Catalog;
use fuul_storage_core::{
    key_settings::auth_state,
    rpd_ledger::{key_hash, RpdReadView},
    Result,
};
use serde_json::{json, Map, Value};
use std::{collections::HashSet, path::Path};

mod batch;
mod profile;
pub use batch::{BatchRequest, plan_batch};
pub use profile::{profile_files, verify_review_root};

/// Query only. Never migrate settings, reserve quota or instantiate a client.
pub fn snapshot_disposable(root: &Path) -> Result<Value> {
    let (rows, ledger) = profile::review_inputs(root)?;
    snapshot(&rows, &ledger)
}

fn history_pending(row: &Value) -> bool {
    if row.get("requests").is_some() || row.get("exhausted_at").is_some() {
        return true;
    }
    match row.get("status_by_model") {
        None => false,
        Some(models) => models.as_object().is_none_or(|models| {
            models.values().any(|status| {
                !status.is_object()
                    || status
                        .get("requests")
                        .is_some_and(|requests| requests.as_array().is_none_or(|r| !r.is_empty()))
            })
        }),
    }
}

fn model_review(
    ledger: &RpdReadView,
    provider: &Value,
    model: &Value,
    row: &Value,
    key: &str,
    now: f64,
) -> Result<Value> {
    let id = model["id"].as_str().ok_or("missing model id")?;
    let budget = Budget::new(provider, model);
    let pending = history_pending(row);
    let used = if pending {
        None
    } else {
        Some(ledger.count_requests(&budget.scope(key, now))?)
    };
    let remaining = used
        .filter(|_| budget.limit > 0)
        .map(|n| (budget.limit - n).max(0));
    let eligible = !pending
        && valid_key(key)
        && usable(row, provider, id, now)
        && remaining.is_none_or(|n| n > 0);
    Ok(json!({
        "used":used,"remaining":remaining,"eligible":eligible,
        "history_pending":pending
    }))
}

/// Bounded, secret-free snapshot. The execution path must recheck actual admission.
pub fn snapshot(settings: &Value, ledger_path: &Path) -> Result<Value> {
    let rows = settings["api_keys_with_status"]
        .as_array()
        .ok_or("copied profile requires migrated key settings")?;
    if rows.len() > 128 {
        return Err("too many key records for pilot review".into());
    }
    let ledger = RpdReadView::open(ledger_path)?;
    let catalog = Catalog::packaged()?;
    let provider = &catalog.providers()["gemini"];
    let cards = provider["models"].as_object().ok_or("missing models")?;
    let now = wall_time()?;
    let mut keys = Vec::new();
    let mut seen = HashSet::new();
    for row in rows.iter().filter(|row| row["provider"] == "gemini") {
        let key = row["key"].as_str().ok_or("missing saved key")?;
        let hash = key_hash(key);
        if !seen.insert(hash.clone()) {
            return Err("ambiguous saved key".into());
        }
        let mut models = Map::new();
        for card in cards.values().filter(|card| card["legacy_model"] != true) {
            let id = card["id"].as_str().ok_or("missing model id")?;
            models.insert(
                id.to_owned(),
                model_review(&ledger, provider, card, row, key, now)?,
            );
        }
        keys.push(json!({"key_sha256":hash,"auth":auth_state(row),"models":models}));
    }
    Ok(json!({"status":"LOCAL_KEY_REVIEW","production_authority":false,"keys":keys}))
}
