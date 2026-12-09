//! Bridge original key settings to session admission and provider evidence.
//! Settings writes are not part of the RPD hot path.
use crate::{
    model_state::card,
    quota::Quota,
    session::{KeyLease, Session},
    types::{Error, Result},
};
use fuul_provider_core::{network::Config, quota_window, transport::Attempt};
use fuul_storage_core::{
    key_settings::{auth_state, KeySettings},
    rpd_ledger::RpdLedger,
};
use serde_json::Value;
use std::{
    path::Path,
    sync::Arc,
    time::{SystemTime, UNIX_EPOCH},
};

impl Session {
    /// Caller supplies the selected credentials and explicitly resolved model.
    /// Startup is a blocking operation; perform it off the GUI thread.
    pub fn open_from_settings(
        provider: Value,
        proxy: &Value,
        selected: &[String],
        settings_path: &Path,
        ledger_path: &Path,
        initial_model: &str,
        network: Config,
    ) -> Result<Self> {
        let store = KeySettings::new(settings_path);
        let ledger = Arc::new(RpdLedger::open(ledger_path).map_err(|_| Error::Storage)?);
        let rows = store.prepare(&ledger).map_err(|_| Error::Storage)?;
        let keys = eligible(&provider, &ledger, &rows, selected, initial_model)?;
        let mut session = Self::open(provider, proxy, keys, ledger_path, network)?;
        session.settings = Some(store);
        session.saved_keys = rows;
        Ok(session)
    }
}

fn eligible(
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

fn valid_key(key: &str) -> bool {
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

fn usable(row: &Value, provider: &Value, model: &str, now: f64) -> bool {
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

fn wall_time() -> Result<f64> {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|duration| duration.as_secs_f64())
        .map_err(|_| Error::Storage)
}

impl KeyLease<'_> {
    pub(crate) fn check_saved_quota(&self, model: &str) -> Result<()> {
        if self.session.settings.is_none() {
            return Ok(());
        }
        let row = self
            .session
            .saved_keys
            .iter()
            .find(|row| row["key"] == self.key.as_str())
            .ok_or(Error::Admission)?;
        if !usable(row, &self.session.provider, model, wall_time()?) {
            return Err(Error::Budget {
                remaining: 0,
                required: 1,
            });
        }
        Ok(())
    }

    pub(crate) async fn save_verified(&self, attempt: &Attempt) -> Option<bool> {
        let store = self.session.settings.clone()?;
        if !attempt.auth_verified || attempt.http_status != Some(200) {
            return None;
        }
        let key = self.key.clone();
        let now = match wall_time() {
            Ok(now) => now,
            Err(_) => return Some(false),
        };
        Some(
            tokio::task::spawn_blocking(move || {
                store.mark_auth(&key, "verified", "provider_accepted", Some(200), now).is_ok()
            })
            .await
            .unwrap_or(false),
        )
    }

    /// Worker-level persistence; call from the worker or a blocking task,
    /// never directly on the GUI thread.
    pub(crate) fn save_worker_status(
        &self,
        model: &str,
        action: &str,
        error: &Value,
    ) -> Option<bool> {
        let store = self.session.settings.as_ref()?;
        let now = match wall_time() {
            Ok(now) => now,
            Err(_) => return Some(false),
        };
        match action {
            "REJECT_AUTH" => {
                let http = error["http_status"]
                    .as_u64()
                    .and_then(|n| u16::try_from(n).ok());
                Some(store.mark_auth(&self.key, "rejected", "provider_rejected", http, now).is_ok())
            }
            // Local RPD denial is already durable in SQLite. Do not extend
            // the reset window by writing a fresh exhaustion timestamp.
            "EXHAUST_QUOTA" if error["kind"] == "QUOTA_EXCEEDED" => {
                Some(store.mark_exhausted(&self.key, model, now).is_ok())
            }
            _ => None,
        }
    }
}

#[cfg(test)]
mod tests;
