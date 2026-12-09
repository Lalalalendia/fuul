//! Request validation, role-specific generation settings and health taxonomy
//! from the immutable Python API handler.
use crate::types::{Error, Result};
use fuul_provider_core::{network::Outcome, scheduler::Limits};
use serde_json::{json, Value};

pub(crate) fn integer(value: &Value) -> i64 {
    value
        .as_i64()
        .or_else(|| value.as_str().and_then(|s| s.trim().parse().ok()))
        .unwrap_or(0)
}

fn configured<'a>(model: &'a Value, provider: &'a Value, name: &str) -> &'a Value {
    model.get(name).unwrap_or(&provider[name])
}

pub(crate) fn limits(model: &Value, provider: &Value) -> Limits {
    Limits::new(
        integer(configured(model, provider, "rpm")),
        integer(configured(model, provider, "tpm")),
        configured(model, provider, "rps").as_f64().unwrap_or(0.0),
    )
}

pub(crate) fn role_settings(settings: &Value, role: &str) -> Value {
    let mut result = settings.clone();
    if !result.is_object() {
        return result;
    }
    let temperature = match role {
        "missing_repair"
        | "alignment_repair"
        | "missing_unit_repair"
        | "deterministic_repair"
        | "targeted_repair" => Some(0.20),
        "completeness_repair" => Some(0.25),
        "repair_verify" | "chapter_context" | "semantic_preflight" => Some(0.15),
        _ => None,
    };
    result["temperature_override"] = json!(temperature);
    result
}

pub(crate) fn envelope(model: &Value, provider: &Value, settings: &Value) -> Result<i64> {
    if !settings.is_object() {
        return Err(Error::InvalidEnvelope);
    }
    let configured_output = integer(&model["max_output_tokens"]).max(0);
    let output = if settings["max_output_tokens"].is_null() {
        configured_output
    } else {
        integer(&settings["max_output_tokens"])
    };
    if output < 0 || (configured_output > 0 && output > configured_output) {
        return Err(Error::InvalidEnvelope);
    }
    let bytes = |name: &str| settings[name].as_str().unwrap_or("").len() as i64;
    let size = bytes("prompt").saturating_add(bytes("system_instruction"));
    let tokens = size.saturating_add(512).saturating_add(output);
    let context = model
        .get("context_length")
        .unwrap_or(&model["context_window"]);
    let ceilings = [
        (tokens, integer(context)),
        (
            size.saturating_add(4096),
            integer(configured(model, provider, "max_request_bytes")),
        ),
        (tokens, integer(configured(model, provider, "tpm"))),
    ];
    if ceilings
        .into_iter()
        .any(|(cost, cap)| cap > 0 && cost > cap)
    {
        return Err(Error::InvalidEnvelope);
    }
    Ok(tokens)
}

pub(crate) fn health(outcome: &Value) -> (Outcome, f64) {
    let reason = outcome["reason"].as_str().unwrap_or("");
    let state = match outcome["kind"].as_str().unwrap_or("") {
        "CANCEL" | "TRANSPORT_STALLED" => Outcome::Neutral,
        _ if outcome["availability_scope"] == "unknown" || reason == "TRANSPORT_STALLED" => {
            Outcome::Neutral
        }
        "PROVIDER_UNAVAILABLE" => Outcome::ProviderError,
        "NETWORK" => Outcome::NetworkError,
        "PARTIAL_GENERATION" if outcome["network_partial"] == true => Outcome::NetworkError,
        _ => Outcome::Success,
    };
    let delay = match state {
        Outcome::ProviderError => outcome["delay_seconds"].as_f64().unwrap_or(0.0),
        _ => 0.0,
    };
    (state, delay)
}
