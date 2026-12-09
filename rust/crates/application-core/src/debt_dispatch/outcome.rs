//! Commit completed jobs independently; release only unresolved current
//! jobs with a counted reason, then let the owner release untouched packs.
use super::claimed::Claimed;
use crate::{
    session::KeyLease,
    types::{Error, Execution, Result},
};
use fuul_source_core::debt_response;
use serde_json::{json, Map, Value};

/// A stop is a manager-visible condition, not another automatic API call.
pub(super) fn apply(
    execution: &Execution,
    pack: &Value,
    ids: &[String],
    guard: &mut Claimed<'_>,
    commits: &mut Vec<Value>,
    released: &mut usize,
    stop: &mut Option<Value>,
) -> Result<bool> {
    let outcome = &execution.attempt.outcome;
    if outcome["status"] == "ok" {
        let parsed = parse(outcome["text"].as_str().unwrap_or(""), pack)?;
        commits.push(guard.commit(map(&parsed, "accepted")?, map(&parsed, "errors")?)?);
        return Ok(false);
    }
    if outcome["kind"] == "PARTIAL_GENERATION" {
        let parsed = parse(outcome["partial_text"].as_str().unwrap_or(""), pack)?;
        let accepted = map(&parsed, "accepted")?;
        if !accepted.is_empty() {
            commits.push(guard.commit(accepted, &Map::new())?);
        }
    }
    let reason = release_reason(outcome);
    *released += guard.release(ids, &reason)?;
    *stop = Some(json!({
        "kind":outcome["kind"],"reason":reason,"model_id":execution.model_id,
        "http_status":execution.attempt.http_status,
        "delay_seconds":outcome["delay_seconds"],
        "key_status_saved":execution.key_status_saved
    }));
    Ok(true)
}

fn parse(raw: &str, pack: &Value) -> Result<Value> {
    debt_response::parse(raw, pack).map_err(|_| Error::InvalidConfiguration)
}

fn map<'a>(parsed: &'a Value, key: &str) -> Result<&'a Map<String, Value>> {
    parsed[key].as_object().ok_or(Error::InvalidConfiguration)
}

fn release_reason(outcome: &Value) -> String {
    let kind = outcome["kind"].as_str().unwrap_or("API_ERROR");
    if matches!(
        kind,
        "NETWORK" | "PROVIDER_UNAVAILABLE" | "TRANSPORT_STALLED" | "TEMPORARY_LIMIT" | "CANCEL"
    ) || outcome["network_partial"] == true
    {
        return format!("NON_COUNTABLE {kind}");
    }
    if kind == "PARTIAL_GENERATION" {
        return outcome["reason"]
            .as_str()
            .unwrap_or("PARTIAL_GENERATION")
            .to_uppercase();
    }
    kind.to_owned()
}

pub(super) fn admission(
    lease: &KeyLease<'_>,
    error: Error,
    ids: &[String],
    guard: &mut Claimed<'_>,
    released: &mut usize,
    stop: &mut Option<Value>,
) -> Result<()> {
    let reason = match error {
        Error::Budget {
            remaining,
            required,
        } => {
            lease.exhaust()?;
            *stop = Some(
                json!({"kind":"REQUEST_BUDGET","remaining":remaining,"required":required,
                "session_action":"DRAIN_WORKER"}),
            );
            "RPD budget exhausted before debt provider start"
        }
        Error::Cancelled => "cancelled before provider start",
        Error::Draining => "graceful shutdown before provider start",
        Error::InvalidEnvelope => "VALIDATION: Request envelope rejected for singleton",
        Error::Transport => "TRANSPORT: executor failed after admission",
        other => return Err(other),
    };
    *released += guard.release(ids, reason)?;
    if stop.is_none() {
        *stop = Some(json!({"kind":"ADMISSION_STOP","reason":reason}));
    }
    Ok(())
}
