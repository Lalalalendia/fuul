//! Reconcile untrusted provider output into the selected leaf scope before
//! saving. No hidden retries and no fabricated coverage after a stop.
use super::authority;
use crate::{chapter_primary::scope::Owned,types::{Error,Execution,Result}};
use fuul_source_core::{chapter_split,translation_coverage};
use fuul_storage_core::queue::Queue;
use serde_json::{json,Value};

pub(super) fn save(queue: &Queue, owned: &Owned, scope: &chapter_split::Scope, checkpoint: &Value,
    prepared: &Value, execution: &Execution, now: f64) -> Result<Value> {
    let outcome = &execution.attempt.outcome;
    let ok = outcome["status"] == "ok";
    let partial = outcome["kind"] == "PARTIAL_GENERATION";
    let attempt = json!({"model_id":execution.model_id,"http_status":execution.attempt.http_status,
        "status":outcome["status"],"kind":outcome["kind"],"reason":outcome["reason"],
        "network_partial":outcome["network_partial"],"delay_seconds":outcome["delay_seconds"],
        "remaining_before":execution.remaining_before,"remaining_after":execution.remaining_after,
        "key_status_saved":execution.key_status_saved});
    if !ok && !partial {
        return Ok(json!({"status":"PROVIDER_STOP","attempt":attempt}));
    }
    let raw = outcome[if ok {"text"} else {"partial_text"}].as_str().unwrap_or("");
    let atoms = prepared["atoms"].as_array().ok_or(Error::InvalidConfiguration)?;
    let job = prepared["job_id"].as_str().ok_or(Error::InvalidConfiguration)?;
    let coverage = translation_coverage::reconcile(raw,atoms,job,true).map_err(|_| Error::InvalidConfiguration)?;
    translation_coverage::assert_scope(&coverage,atoms).map_err(|_| Error::InvalidConfiguration)?;
    if partial && coverage.segments.is_empty() {
        return Ok(json!({"status":"PROVIDER_STOP","attempt":attempt}));
    }
    let next = chapter_split::save_paid(scope.input(),checkpoint,&translation_coverage::checkpoint(&coverage))
        .map_err(|_| Error::InvalidConfiguration)?;
    let mut result = authority::stage(queue,owned,&next,&[],now,"SPLIT_PENDING")?;
    result["attempt"] = attempt;
    Ok(result)
}
