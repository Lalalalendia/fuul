//! Reconcile and save coverage before rendering; retry local work without
//! charging RPD again. The full residual/window planner remains separate.
use super::scope::Owned;
use crate::{
    chapter_publish::PublishChapter,
    types::{Error, Execution, Result},
};
use fuul_source_core::{chapter_pipeline, primary_debts, translation_coverage};
use fuul_storage_core::queue::Queue;
use serde_json::{json, Value};

pub(super) fn save(
    queue: &Queue,
    owned: &Owned,
    prepared: &Value,
    execution: &Execution,
) -> Result<Value> {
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
    if partial && coverage.segments.is_empty() {
        return Ok(json!({"status":"PROVIDER_STOP","attempt":attempt}));
    }
    let checkpoint = json!({"mode":"coverage_v2","coverage":translation_coverage::checkpoint(&coverage),
        "source_hash":owned.hash,"root_request_id":Value::Null});
    let saved = queue
        .save_primary_response(&owned.view, &checkpoint)
        .map_err(|_| Error::Storage)?;
    Ok(json!({"status":if saved {"PRIMARY_SAVED"} else {"STALE_OWNER"},"attempt":attempt}))
}

pub(super) fn resume(queue: &Queue, input: PublishChapter<'_>, owned: Owned) -> Result<Value> {
    let checkpoint = &owned.view.payload()[3]["recovery_checkpoint"];
    if checkpoint["mode"] != "coverage_v2" {
        return Ok(json!({"status":"UNSUPPORTED_CHECKPOINT"}));
    }
    if checkpoint["_fuul_primary_pending"] != true {
        return owned.publish(queue, input);
    }
    let job = checkpoint["coverage"]["job_id"]
        .as_str()
        .ok_or(Error::InvalidConfiguration)?;
    let result = chapter_pipeline::finish(
        &owned.source,
        &owned.chapter,
        job,
        &owned.hash,
        "",
        Some(&checkpoint["coverage"]),
        &[],
        input.local.chapter_no,
        &owned.document,
        input.local.glossary,
    )
    .map_err(|_| Error::InvalidConfiguration)?;
    let jobs = match result["status"].as_str() {
        Some("READY_FOR_REVIEW") => Vec::new(),
        Some("NEEDS_REPAIR") => {
            match primary_debts::materialize(owned.view.parent(), &owned.chapter, &result) {
                Ok(jobs) if !jobs.is_empty() => jobs,
                _ => {
                    return Ok(
                        json!({"status":"NEEDS_RECOVERY_PLANNER","debt_count":result["debts"].as_array().map_or(0,Vec::len)}),
                    )
                }
            }
        }
        _ => return Err(Error::InvalidConfiguration),
    };
    if !queue
        .stage_primary_plan(&owned.view, &jobs, input.now)
        .map_err(|_| Error::Storage)?
    {
        return Ok(json!({"status":"STALE_OWNER"}));
    }
    if !jobs.is_empty() {
        return Ok(json!({"status":"DEFERRED","debt_count":jobs.len()}));
    }
    owned.publish(queue, input)
}
