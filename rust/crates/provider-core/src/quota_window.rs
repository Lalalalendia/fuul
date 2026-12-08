//! RPD windows and exhaustion policy. Explicit wall clock; portable IANA data.
//! Python pytz replaces hour/minute while retaining today's UTC offset; preserve
//! that contract even on DST transition days rather than silently changing it.
use chrono::{DateTime, Offset, Utc};
use chrono_tz::Tz;
use serde_json::{json, Value};

const DAY: f64 = 86400.0;

fn numeric(value: &Value) -> Option<f64> {
    value
        .as_f64()
        .or_else(|| value.as_str().and_then(|s| s.trim().parse().ok()))
        .or_else(|| value.as_bool().map(|b| if b { 1.0 } else { 0.0 }))
        .filter(|n| n.is_finite())
}

fn rolling_duration(policy: &Value) -> f64 {
    numeric(&policy["duration_hours"])
        .filter(|n| *n != 0.0)
        .unwrap_or(24.0)
        .max(0.0)
        * 3600.0
}

fn int_setting(policy: &Value, name: &str, default: u32) -> Option<u32> {
    let Some(value) = policy.get(name) else {
        return Some(default);
    };
    if value.is_null() || value.as_str() == Some("") {
        return Some(0);
    }
    let n = if let Some(s) = value.as_str() {
        s.trim().parse::<i64>().ok()?
    } else {
        numeric(value)? as i64
    };
    u32::try_from(n).ok()
}

fn daily_reset(now: f64, policy: &Value, timezone_available: bool) -> Option<f64> {
    if !timezone_available || !now.is_finite() {
        return None;
    }
    let zone = policy["timezone"]
        .as_str()
        .filter(|s| !s.is_empty())
        .unwrap_or("UTC")
        .parse::<Tz>()
        .ok()?;
    // Round like datetime.fromtimestamp to microseconds before replacing fields.
    let seconds = now.floor() as i64;
    let micros = ((now - now.floor()) * 1_000_000.0).round() as u32;
    let utc = DateTime::<Utc>::from_timestamp(
        seconds + i64::from(micros / 1_000_000),
        (micros % 1_000_000) * 1000,
    )?;
    let local = utc.with_timezone(&zone);
    let hour = int_setting(policy, "reset_hour", 0)?;
    let minute = int_setting(policy, "reset_minute", 1)?;
    let local_midnight = local.date_naive().and_hms_opt(hour, minute, 0)?;
    let offset = local.offset().fix().local_minus_utc();
    let reset = local_midnight.and_utc().timestamp() as f64 - f64::from(offset);
    // The local date/offset comes from the current instant, not the reset date.
    Some(reset)
}

pub fn window_start(policy: &Value, now: f64, timezone_available: bool) -> f64 {
    match policy["type"].as_str() {
        Some("rolling") => now - rolling_duration(policy),
        Some("daily") => daily_reset(now, policy, timezone_available)
            .map(|reset| if reset > now { reset - DAY } else { reset })
            .unwrap_or(now - DAY),
        _ => now - DAY,
    }
}

/// Mirrors the original exhausted_at/level gate, not the ledger's remaining count.
pub fn limit_active(
    policy: &Value,
    exhausted_at: Option<f64>,
    level: i64,
    now: f64,
    timezone_available: bool,
) -> bool {
    let Some(exhausted) = exhausted_at.filter(|v| *v != 0.0 && v.is_finite()) else {
        return false;
    };
    if level < 2 {
        return false;
    }
    match policy["type"].as_str() {
        Some("rolling") => {
            now < exhausted + numeric(&policy["duration_hours"]).unwrap_or(24.0) * 3600.0
        }
        Some("daily") if policy["timezone"].as_str().is_some_and(|s| !s.is_empty()) => {
            if let Some(reset) = daily_reset(now, policy, timezone_available) {
                exhausted > if reset > now { reset - DAY } else { reset }
            } else {
                now < exhausted + DAY
            }
        }
        _ => now < exhausted + DAY,
    }
}

pub fn next_reset(
    policy: &Value,
    exhausted_at: Option<f64>,
    now: f64,
    timezone_available: bool,
) -> Option<f64> {
    let exhausted = exhausted_at.filter(|v| *v != 0.0 && v.is_finite())?;
    Some(match policy["type"].as_str() {
        Some("rolling") => exhausted + numeric(&policy["duration_hours"]).unwrap_or(24.0) * 3600.0,
        Some("daily") if policy["timezone"].as_str().is_some_and(|s| !s.is_empty()) => {
            daily_reset(now, policy, timezone_available)
                .map(|reset| if reset <= now { reset + DAY } else { reset })
                .unwrap_or(exhausted + DAY)
        }
        _ => exhausted + DAY,
    })
}

/// Resolve the same provider/model scope as SettingsManager._provider_budget_spec.
/// Model names are not used as bucket IDs; shared counts include only provider IDs.
pub fn budget_spec(providers: &Value, key_info: &Value, model: &str) -> Value {
    let provider = key_info["provider"]
        .as_str()
        .filter(|s| !s.is_empty())
        .unwrap_or("default");
    let config = providers
        .get(provider)
        .filter(|v| v.is_object())
        .cloned()
        .unwrap_or(json!({}));
    let policy = config
        .get("reset_policy")
        .cloned()
        .unwrap_or(json!({"type":"rolling","duration_hours":24}));
    let shared = crate::truth(&config["shared_request_counter"]);
    let mut ids: Vec<_> = config["models"]
        .as_object()
        .into_iter()
        .flat_map(|m| m.values())
        .filter_map(|m| m["id"].as_str())
        .filter(|s| !s.is_empty())
        .map(str::to_owned)
        .collect();
    if ids.is_empty() && !model.is_empty() {
        ids.push(model.to_owned());
    }
    // Counting is set-based in the original SQL; canonicalize diagnostics.
    ids.sort();
    json!({"provider":provider,"config":config,"policy":policy,"shared":shared,"model_ids":ids})
}
