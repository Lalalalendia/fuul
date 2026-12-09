//! Queue-owned parent, canonical source-unit preflight, local transition
//! and final project registration through the accepted publication path.
use crate::{
    chapter_primary::{scope::Owned, PrimaryChapter},
    types::{Error, Execution, Result},
};
use fuul_source_core::{
    chapter_split::{self, Scope},
    translation_coverage,
};
use fuul_storage_core::{epub_project::ProjectChapter, quality_store::QualityStore, queue::Queue};
use serde_json::{json, Value};

pub(super) fn load(
    owned: &Owned,
    input: &PrimaryChapter<'_>,
    soft_target: usize,
    log_prefix: &str,
) -> Result<(Scope, Value)> {
    let prior = &owned.view.payload()[3]["recovery_checkpoint"];
    let mut store = QualityStore::open(input.publication.project).map_err(|_| Error::Storage)?;
    let snapshot = store
        .register_source(&owned.chapter, &owned.source, input.publication.now)
        .map_err(|_| Error::Storage)?;
    let scope = if owned.saved() {
        if prior["mode"] != "split_v2" {
            return Err(Error::InvalidConfiguration);
        }
        Scope::from_checkpoint(
            &owned.source,
            &owned.chapter,
            &snapshot.document_id,
            &snapshot.units,
            prior,
        )
    } else {
        if !(1..=80).contains(&soft_target)
            || log_prefix.is_empty()
            || !owned.view.debts().is_empty()
            || !owned.view.payload()[3]["partial_translation"].is_null()
        {
            return Err(Error::InvalidConfiguration);
        }
        Scope::new(
            &owned.source,
            &owned.chapter,
            &snapshot.document_id,
            &snapshot.units,
            log_prefix,
            soft_target,
        )
    }
    .map_err(|_| Error::InvalidConfiguration)?;
    let mut checkpoint = if owned.saved() {
        chapter_split::restore(scope.input(), prior)
    } else {
        chapter_split::build(scope.input())
    }
    .map_err(|_| Error::InvalidConfiguration)?;
    checkpoint["source_hash"] = json!(owned.hash);
    Ok((scope, checkpoint))
}

pub(super) fn stage(
    queue: &Queue,
    owned: &Owned,
    checkpoint: &Value,
    jobs: &[Value],
    now: f64,
    status: &str,
) -> Result<Value> {
    let saved = queue
        .stage_split(&owned.view, checkpoint, jobs, now)
        .map_err(|_| Error::Storage)?;
    Ok(json!({"status":if saved {status} else {"STALE_OWNER"},"debt_count":jobs.len()}))
}

pub(super) fn settle(queue: &Queue, owned: &Owned, result: &Value, now: f64) -> Result<Value> {
    let status = result["status"]
        .as_str()
        .ok_or(Error::InvalidConfiguration)?;
    if !matches!(status, "SPLIT_PENDING" | "DEFERRED") {
        return Ok(result.clone());
    }
    let jobs = result["jobs"]
        .as_array()
        .ok_or(Error::InvalidConfiguration)?;
    stage(queue, owned, &result["checkpoint"], jobs, now, status)
}

pub(super) fn publish(
    queue: &Queue,
    owned: &Owned,
    input: &PrimaryChapter<'_>,
    scope: &Scope,
    checkpoint: &Value,
) -> Result<Value> {
    let mut review = scope
        .review(&owned.source, checkpoint)
        .map_err(|_| Error::InvalidConfiguration)?
        .ok_or(Error::InvalidConfiguration)?;
    let epub = owned.view.payload()[1]
        .as_str()
        .ok_or(Error::InvalidConfiguration)?;
    review["task_id"] = json!(owned.view.parent());
    review["source_hash"] = json!(owned.hash);
    review["chapter_path"] = json!(owned.chapter);
    review["epub_path"] = json!(epub);
    review["status"] = json!("READY_FOR_REVIEW");
    let p = &input.publication;
    queue
        .publish_finalization(
            &owned.view,
            ProjectChapter {
                project: p.project,
                output_directory: p.output_directory,
                epub,
                chapter: &owned.chapter,
                suffix: p.suffix,
                provider: p.provider,
                source: &owned.source,
                review: &review,
                overwrite: p.overwrite,
                now: p.now,
            },
        )
        .map(|result| result.unwrap_or_else(|| json!({"status":"STALE_OWNER"})))
        .map_err(|_| Error::Storage)
}

pub(super) fn save(
    queue: &Queue,
    owned: &Owned,
    scope: &chapter_split::Scope,
    checkpoint: &Value,
    prepared: &Value,
    execution: &Execution,
    now: f64,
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
    let next = chapter_split::save_paid(
        scope.input(),
        checkpoint,
        &translation_coverage::checkpoint(&coverage),
    )
    .map_err(|_| Error::InvalidConfiguration)?;
    let mut result = stage(queue, owned, &next, &[], now, "SPLIT_PENDING")?;
    result["attempt"] = attempt;
    Ok(result)
}
