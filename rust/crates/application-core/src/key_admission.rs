//! Initial credential eligibility and per-model quota metadata gates.
use crate::{
    model_state::card,
    quota::Quota,
    types::{Error, Result},
};
use fuul_provider_core::quota_window;
use fuul_storage_core::{key_settings::auth_state, rpd_ledger::RpdLedger};
use serde_json::Value;
use std::{
    sync::Arc,
    time::{SystemTime, UNIX_EPOCH},
};

pub(crate) fn eligible(
    provider: &Value,
    ledger: &Arc<RpdLedger>,
    rows: &[Value],
    selected: &[String],
    model_id: &str,
) -> Result<Vec<String>> {
    let model = card(provider, model_id).ok_or(Error::InvalidConfiguration)?;
    let now = wall_time()?;
    let mut keys = Vec::new();
    for key in selected {
        let Some(row) = rows.iter().find(|row| row["key"] == key.as_str()) else {
            continue;
        };
        if !valid_key(key) || !usable(row, provider, model_id, now) {
            continue;
        }
        let quota = Quota::new(ledger.clone(), provider, key, model, "translation");
        match quota.check() {
            Ok(()) => keys.push(key.clone()),
            Err(Error::Budget { .. }) => {}
            Err(error) => return Err(error),
        }
    }
    Ok(keys)
}

pub(crate) fn valid_key(key: &str) -> bool {
    let body = if let Some(body) = key.strip_prefix("AIza") {
        (body.len() == 35).then_some(body)
    } else {
        key.strip_prefix("AQ.")
            .filter(|body| (40..=256).contains(&body.len()))
    };
    body.is_some_and(|body| {
        body.bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'_' | b'-'))
    })
}

pub(crate) fn usable(row: &Value, provider: &Value, model: &str, now: f64) -> bool {
    let status = &row["status_by_model"][model];
    row["provider"].as_str() == Some("gemini")
        && auth_state(row) != "rejected"
        && !quota_window::limit_active(
            &provider["reset_policy"],
            status["exhausted_at"].as_f64(),
            status["exhausted_level"].as_i64().unwrap_or(0),
            now,
            true,
        )
}

pub(crate) fn wall_time() -> Result<f64> {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|duration| duration.as_secs_f64())
        .map_err(|_| Error::Storage)
}
