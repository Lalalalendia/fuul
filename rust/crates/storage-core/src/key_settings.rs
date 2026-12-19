//! Original settings.json key metadata. Keep unrelated user settings and
//! SQLite request history intact; do not log credentials or settings bodies.
use crate::{rpd_ledger::RpdLedger, settings_io};
use serde_json::{json, Value};
use std::{
    io,
    path::{Path, PathBuf},
};

#[derive(Clone)]
pub struct KeySettings {
    path: PathBuf,
}

impl KeySettings {
    pub fn new(path: &Path) -> Self {
        Self {
            path: path.to_owned(),
        }
    }

    fn edit<T>(&self, edit: impl FnOnce(&mut Value) -> io::Result<(T, bool)>) -> io::Result<T> {
        let _lock = settings_io::lock(&self.path)?;
        let mut settings = settings_io::read(&self.path)?;
        let (result, changed) = edit(&mut settings)?;
        if changed {
            settings_io::write(&self.path, &settings)?;
        }
        Ok(result)
    }

    /// Import nested legacy history before clearing it from JSON. Repeating
    /// after a failed JSON replacement is safe: the ledger uses stable IDs.
    /// Ancient flat records with ambiguous model identity fail closed.
    pub fn prepare(&self, ledger: &RpdLedger) -> io::Result<Vec<Value>> {
        self.edit(|settings| {
            let mut changed = migrate_list(settings)?;
            let records = rows_mut(settings)?;
            for row in records.iter_mut() {
                changed |= import_row(row, ledger)?;
            }
            Ok((records.clone(), changed))
        })
    }

    pub fn mark_auth(
        &self,
        key: &str,
        state: &str,
        reason: &str,
        http_status: Option<u16>,
        now: f64,
    ) -> io::Result<bool> {
        validate_time(now)?;
        self.edit(|settings| {
            let row = find(settings, key)?;
            let changed = update_auth(row, state, reason, http_status, now);
            Ok((changed, changed))
        })
    }

    pub fn mark_exhausted(&self, key: &str, model: &str, now: f64) -> io::Result<()> {
        validate_time(now)?;
        self.edit(|settings| {
            let status = model_status(find(settings, key)?, model)?;
            status["exhausted_at"] = json!(now);
            status["exhausted_level"] = json!(2);
            Ok(((), true))
        })
    }

    /// Manual reset is metadata-only. It does not erase real provider starts.
    pub fn clear(&self, key: &str, model: &str, now: f64) -> io::Result<bool> {
        validate_time(now)?;
        self.edit(|settings| {
            let row = find(settings, key)?;
            let status = model_status(row, model)?;
            let mut changed = false;
            if !status["exhausted_at"].is_null() {
                status["exhausted_at"] = Value::Null;
                status["exhausted_level"] = json!(0);
                changed = true;
            }
            if auth_state(row) == "rejected" {
                changed |= update_auth(row, "unverified", "manual_reset", None, now);
            }
            Ok((changed, changed))
        })
    }
}

fn validate_time(now: f64) -> io::Result<()> {
    if !now.is_finite() {
        return Err(settings_io::invalid());
    }
    Ok(())
}

pub fn auth_state(row: &Value) -> &'static str {
    match row["auth_status"]["state"]
        .as_str()
        .unwrap_or("")
        .trim()
        .to_lowercase()
        .as_str()
    {
        "verified" => "verified",
        "rejected" => "rejected",
        _ => "unverified",
    }
}

fn update_auth(
    row: &mut Value,
    state: &str,
    reason: &str,
    http_status: Option<u16>,
    now: f64,
) -> bool {
    let state = match state.trim().to_lowercase().as_str() {
        "verified" => "verified",
        "rejected" => "rejected",
        _ => "unverified",
    };
    let reason: String = reason.chars().take(1000).collect();
    let old = &row["auth_status"];
    if old["state"] == state && old["reason"] == reason && old["http_status"] == json!(http_status)
    {
        return false;
    }
    row["auth_status"] = json!({
        "state":state,"reason":reason,"http_status":http_status,"updated_at":now
    });
    true
}

fn rows_mut(settings: &mut Value) -> io::Result<&mut Vec<Value>> {
    settings["api_keys_with_status"]
        .as_array_mut()
        .ok_or_else(settings_io::invalid)
}

pub(crate) fn migrate_list(settings: &mut Value) -> io::Result<bool> {
    let current = settings.get("api_keys_with_status");
    if current.is_some_and(|value| !value.is_array()) {
        return Err(settings_io::invalid());
    }
    if current
        .and_then(Value::as_array)
        .is_some_and(|rows| !rows.is_empty())
    {
        return Ok(false);
    }
    let Some(legacy) = settings.get("api_keys") else {
        if current.is_none() {
            settings["api_keys_with_status"] = json!([]);
        }
        return Ok(false);
    };
    let keys = legacy.as_array().ok_or_else(settings_io::invalid)?;
    if keys.iter().any(|key| !key.is_string()) {
        return Err(settings_io::invalid());
    }
    settings["api_keys_with_status"] = json!(keys
        .iter()
        .map(|key| json!({
            "key":key,"provider":"gemini","status_by_model":{}
        }))
        .collect::<Vec<_>>());
    settings.as_object_mut().unwrap().remove("api_keys");
    Ok(true)
}

fn import_row(row: &mut Value, ledger: &RpdLedger) -> io::Result<bool> {
    if !row.is_object() || row.get("exhausted_at").is_some() || row.get("requests").is_some() {
        return Err(settings_io::invalid());
    }
    let key = row["key"]
        .as_str()
        .ok_or_else(settings_io::invalid)?
        .to_owned();
    let provider = row["provider"].as_str().unwrap_or("default").to_owned();
    let Some(models) = row.get_mut("status_by_model") else {
        return Ok(false);
    };
    let models = models.as_object_mut().ok_or_else(settings_io::invalid)?;
    let mut changed = false;
    for (model, status) in models {
        if !status.is_object() {
            return Err(settings_io::invalid());
        }
        if let Some(requests) = status.get("requests") {
            let records = requests.as_array().ok_or_else(settings_io::invalid)?;
            if !records.is_empty() {
                ledger
                    .import_legacy(&key, &provider, model, records)
                    .map_err(|_| io::Error::other("RPD history import failed"))?;
                status["requests"] = json!([]);
                changed = true;
            }
        }
    }
    Ok(changed)
}

fn find<'a>(settings: &'a mut Value, key: &str) -> io::Result<&'a mut Value> {
    rows_mut(settings)?
        .iter_mut()
        .find(|row| row["key"] == key)
        .ok_or_else(|| io::Error::new(io::ErrorKind::NotFound, "key record not found"))
}

fn model_status<'a>(row: &'a mut Value, model: &str) -> io::Result<&'a mut Value> {
    if model.is_empty() || !row.is_object() {
        return Err(settings_io::invalid());
    }
    if row.get("status_by_model").is_none() {
        row["status_by_model"] = json!({});
    }
    let models = row["status_by_model"]
        .as_object_mut()
        .ok_or_else(settings_io::invalid)?;
    let status = models
        .entry(model)
        .or_insert_with(|| json!({"exhausted_at":null,"exhausted_level":0,"requests":[]}));
    if !status.is_object() {
        return Err(settings_io::invalid());
    }
    Ok(status)
}

pub fn valid_gemini_key(key: &str) -> bool {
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

#[cfg(test)]
mod tests;
