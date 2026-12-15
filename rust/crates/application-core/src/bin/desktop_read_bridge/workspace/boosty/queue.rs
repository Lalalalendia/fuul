//! Exact reviewed deferred queue. A second admission follows real reference verification.
use super::{clock::Clock, environment, evidence::Evidence};
use super::super::{rulate_auth::cancellation, rulate_job::request};
use fuul_application_core::{
    boosty_publishing::{
        run_boosty_reviewed_queue, BoostyProfile, BoostyQueueEvent, BoostyQueueReport,
        BoostyQueueStop, Control, PublishResult,
    },
    desktop_job_wire::{acknowledge, emit},
};
use fuul_storage_core::{
    project_store::{publication_review::BoostyReviewRequest, ProjectStore},
    Result,
};
use serde::Deserialize;
use serde_json::{json, Value};
use std::path::Path;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    selection: BoostyReviewRequest,
    expected: String,
    consent: String,
    evidence: Evidence,
    timezone: String,
    now: String,
}

fn terminal(req: &Request, state: &str, saved: usize, rows: Value, closed: bool) -> Result<()> {
    emit(
        &json!({"event":"boosty_finished","action":"publish","account":req.selection.account,
        "project":req.selection.project,"fingerprint":req.expected,"status":state,
        "total":req.selection.posts.len(),"saved":saved,"result":rows,"worker_closed":closed}),
    )
}

fn result(req: &Request, report: BoostyQueueReport) -> Result<()> {
    let state = match report.reason {
        BoostyQueueStop::Completed => "FINISHED",
        BoostyQueueStop::Cancelled => "STOPPED",
        BoostyQueueStop::FailedBeforeClick
        | BoostyQueueStop::NeedsReview
        | BoostyQueueStop::WorkerFault { .. } => "REVIEW_REQUIRED",
    };
    let saved = report.confirmed();
    let closed = report.cleanup_warning.is_none();
    let rows = report
        .results
        .into_iter()
        .map(|(id, outcome)| {
            let state = match outcome {
                PublishResult::Scheduled { .. } => "scheduled",
                PublishResult::Cancelled => "cancelled",
                PublishResult::Failed(_) => "failed",
                PublishResult::Uncertain(_) => "uncertain",
            };
            json!({"id":id,"status":state})
        })
        .collect::<Vec<_>>();
    terminal(req, state, saved, json!({"results":rows}), closed)
}

fn validate_request(req: &Request, project: i64) -> Result<()> {
    if req.consent != "PUBLISH_VERIFIED_BOOSTY_QUEUE"
        || req.selection.project != project
        || req.selection.account <= 0
        || req.selection.posts.is_empty()
        || req.selection.posts.len() > 32
    {
        return Err("explicit scoped Boosty queue required".into());
    }
    Ok(())
}

fn admit(
    root: &Path,
    store: &ProjectStore,
    owner: i64,
    req: &Request,
    clock: &Clock,
) -> Result<BoostyProfile> {
    if store.get_project(req.selection.project)?["account_id"] != owner {
        return Err("Boosty project outside selected Rulate owner".into());
    }
    let review = store.review_boosty(
        &req.selection,
        &clock.local_now().format("%Y-%m-%dT%H:%M:%S").to_string(),
    )?;
    review.require(&req.expected)?;
    clock.validate_dates(&review)?;
    let profile = environment::native_profile(root, store, req.selection.account)?;
    req.evidence.reference(profile.creator())?;
    Ok(profile)
}

fn execute(
    root: &Path,
    driver: &Path,
    store: &mut ProjectStore,
    req: &Request,
    clock: &mut Clock,
) -> Result<BoostyQueueReport> {
    clock.stop = cancellation();
    run_boosty_reviewed_queue(
        store,
        &req.selection,
        &req.expected,
        clock,
        environment::config(root, driver)?,
        req.evidence.selectors(),
        |event| {
            if let BoostyQueueEvent::PostStarted {
                post_id,
                position,
                total,
            } = event
            {
                let _ = emit(&json!({"event":"boosty_progress","id":post_id,"position":position,"total":total}));
            }
        },
    )
}

pub(super) fn run(root: &Path, owner: i64, project: i64, driver: &Path) -> Result<()> {
    let req: Request = request()?;
    validate_request(&req, project)?;
    let mut clock = Clock::new(&req.timezone, &req.now)?;
    let mut writer = environment::writer(root)?;
    let store = writer.workspace_publication_store()?;
    let profile = admit(root, store, owner, &req, &clock)?;
    let total = req.selection.posts.len();
    if !acknowledge("boosty_admit", 0, total)? {
        return terminal(&req, "CANCELLED", 0, Value::Null, true);
    }
    if !req.evidence.verify(root, &profile, driver)? {
        return terminal(
            &req,
            "REVIEW_REQUIRED",
            0,
            json!({"reason":"reference_not_verified"}),
            true,
        );
    }
    if !acknowledge("boosty_verified", 0, total)? {
        return terminal(&req, "CANCELLED", 0, Value::Null, true);
    }
    let report = execute(root, driver, store, &req, &mut clock)?;
    drop(writer);
    result(&req, report)
}
