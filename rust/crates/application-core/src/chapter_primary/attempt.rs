//! Shared original coverage response adapter for all primary request paths.
use crate::types::{Error, Execution, Result};
use fuul_source_core::translation_coverage;
use serde_json::{json, Value};

pub(super) fn decode(prepared: &Value, execution: &Execution) -> Result<(Value, Option<Value>)> {
    let outcome = &execution.attempt.outcome;
    let ok = outcome["status"] == "ok";
    let partial = outcome["kind"] == "PARTIAL_GENERATION";
    let attempt = summary(execution);
    if !ok && !partial {
        return Ok((attempt, None));
    }
    let raw = outcome[if ok { "text" } else { "partial_text" }]
        .as_str()
        .unwrap_or("");
    let atoms = prepared["atoms"]
        .as_array()
        .ok_or(Error::InvalidConfiguration)?;
    let job = prepared["job_id"]
        .as_str()
        .ok_or(Error::InvalidConfiguration)?;
    let coverage = translation_coverage::reconcile(raw, atoms, job, true)
        .map_err(|_| Error::InvalidConfiguration)?;
    translation_coverage::assert_scope(&coverage, atoms)
        .map_err(|_| Error::InvalidConfiguration)?;
    let checkpoint = if partial && coverage.segments.is_empty() {
        None
    } else {
        Some(translation_coverage::checkpoint(&coverage))
    };
    Ok((attempt, checkpoint))
}

pub(super) fn summary(execution: &Execution) -> Value {
    let outcome = &execution.attempt.outcome;
    json!({"model_id":execution.model_id,"http_status":execution.attempt.http_status,
        "status":outcome["status"],"kind":outcome["kind"],"reason":outcome["reason"],
        "network_partial":outcome["network_partial"],"delay_seconds":outcome["delay_seconds"],
        "partial_nonempty":outcome["partial_text"].as_str().is_some_and(|text| !text.trim().is_empty()),
        "remaining_before":execution.remaining_before,"remaining_after":execution.remaining_after,
        "key_status_saved":execution.key_status_saved})
}
