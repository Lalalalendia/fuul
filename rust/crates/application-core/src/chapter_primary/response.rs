//! Reconcile and save coverage before rendering; retry local work without
//! charging RPD again. The full residual/window planner remains separate.
use super::scope::Owned;
use crate::{
    chapter_publish::PublishChapter,
    types::{Error, Execution, Result},
};
use fuul_source_core::{chapter_pipeline, primary_debts};
use fuul_storage_core::queue::Queue;
use serde_json::{json, Value};
use std::{fs, path::Path};

/// Reject an existing checkpoint instead of silently replacing earlier paid coverage.
pub(super) fn check_checkpoint_target(checkpoint: Option<&Path>) -> Result<()> {
    if let Some(path) = checkpoint {
        match fs::symlink_metadata(path) {
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => {}
            _ => return Err(Error::Storage),
        }
    }
    Ok(())
}

pub(super) fn save(
    queue: &Queue,
    owned: &Owned,
    prepared: &Value,
    execution: &Execution,
    durable: Option<&Path>,
) -> Result<Value> {
    let (attempt, coverage) = super::attempt::decode(prepared, execution)?;
    let Some(coverage) = coverage else {
        return Ok(json!({"status":"PROVIDER_STOP","attempt":attempt}));
    };
    let checkpoint = json!({"mode":"coverage_v2","coverage":coverage,
        "source_hash":owned.hash,"source_scope":prepared["source_scope"],
        "root_request_id":Value::Null});
    let saved = queue
        .save_primary_response(&owned.view, &checkpoint)
        .map_err(|_| Error::Storage)?;
    if saved {
        persist_checkpoint(queue, owned, durable)?;
    }
    Ok(json!({"status":if saved {"PRIMARY_SAVED"} else {"STALE_OWNER"},"attempt":attempt}))
}

fn persist_checkpoint(queue: &Queue, owned: &Owned, target: Option<&Path>) -> Result<()> {
    if let Some(target) = target {
        check_checkpoint_target(Some(target))?;
        let epub = owned.view.payload()[1]
            .as_str()
            .ok_or(Error::InvalidConfiguration)?;
        queue
            .save_for_epub(target, Path::new(epub))
            .map_err(|_| Error::Storage)?;
    }
    Ok(())
}

pub(super) fn resume(queue: &Queue, input: PublishChapter<'_>, owned: Owned) -> Result<Value> {
    let checkpoint = &owned.view.payload()[3]["recovery_checkpoint"];
    if checkpoint["mode"] != "coverage_v2" {
        return Ok(json!({"status":"UNSUPPORTED_CHECKPOINT"}));
    }
    if checkpoint["_fuul_primary_pending"] != true {
        return owned.publish(queue, input);
    }
    let planned = plan_pending(queue, &input, &owned)?;
    if planned["status"] != "READY_FOR_LOCAL_FINALIZATION" {
        return Ok(planned);
    }
    owned.publish(queue, input)
}

/// Only materialize missing/invalid coverage; this function never publishes
/// a chapter and cannot call a provider.
fn plan_pending(queue: &Queue, input: &PublishChapter<'_>, owned: &Owned) -> Result<Value> {
    let checkpoint = &owned.view.payload()[3]["recovery_checkpoint"];
    let job = checkpoint["coverage"]["job_id"]
        .as_str()
        .ok_or(Error::InvalidConfiguration)?;
    let body_only =
        chapter_pipeline::owned_body_scope(checkpoint).map_err(|_| Error::InvalidConfiguration)?;
    let result = chapter_pipeline::finish_planned_scope(
        &owned.source,
        &owned.chapter,
        job,
        &owned.hash,
        &checkpoint["coverage"],
        input.local.chapter_no,
        &owned.document,
        input.local.glossary,
        body_only,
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
    Ok(json!({"status":"READY_FOR_LOCAL_FINALIZATION","debt_count":0}))
}

/// Reconstruct a repair plan in a restored private queue, not in the live
/// session. Reject foreign EPUBs, task identities and non-pending snapshots.
pub(crate) fn review_primary_coverage(
    queue: &Queue,
    input: PublishChapter<'_>,
    epub: &Path,
    chapter: &str,
    job: &str,
) -> Result<Value> {
    let view = queue
        .finalization_view(input.local.parent, input.local.worker)
        .map_err(|_| Error::Storage)?
        .ok_or(Error::InvalidConfiguration)?;
    let payload = view.payload();
    let checkpoint = &payload[3]["recovery_checkpoint"];
    if payload[0] != "epub"
        || payload[1].as_str() != epub.to_str()
        || payload[2] != chapter
        || checkpoint["mode"] != "coverage_v2"
        || checkpoint["_fuul_primary_pending"] != true
        || checkpoint["coverage"]["job_id"] != job
        || input.local.source_hash.is_empty()
        || checkpoint["source_hash"] != input.local.source_hash
        || !view.debts().is_empty()
    {
        return Err(Error::InvalidConfiguration);
    }
    let coverage = &checkpoint["coverage"];
    let segments = coverage["segments"]
        .as_array()
        .filter(|rows| !rows.is_empty())
        .ok_or(Error::InvalidConfiguration)?
        .len();
    let missing = coverage["missing_atom_ids"]
        .as_array()
        .ok_or(Error::InvalidConfiguration)?
        .clone();
    let owned = Owned::load(queue, &input)?.ok_or(Error::InvalidConfiguration)?;
    let mut result = plan_pending(queue, &input, &owned)?;
    result["retained_segments"] = json!(segments);
    result["missing_atom_count"] = json!(missing.len());
    result["missing_atom_ids"] = json!(missing);
    result["provider_starts"] = json!(0);
    Ok(result)
}
