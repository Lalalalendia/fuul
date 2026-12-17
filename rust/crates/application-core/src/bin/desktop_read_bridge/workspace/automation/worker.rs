//! Explicit admission, one owned Rulate profile, durable queue state.
use super::{execution, journal};
use crate::workspace::{
    rulate_job::{local_time, request},
    rulate_session::Session,
};
use fuul_application_core::desktop_job_wire::{acknowledge, emit};
use fuul_storage_core::{
    project_store::{automation_queue, ProjectStore},
    Result,
};
use serde::Deserialize;
use serde_json::json;
use std::{
    ffi::{OsStr, OsString},
    path::Path,
};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    run: i64,
    first_project: i64,
    expected: String,
    consent: String,
    now: String,
}

fn terminal(req: &Request, state: &str, report: &execution::Report, closed: bool) -> Result<()> {
    emit(
        &json!({"event":"auto_finished","run":req.run,"fingerprint":req.expected,
        "status":state,"stage":report.stage,"completed":report.completed,
        "published":report.published,"worker_closed":closed}),
    )
}

fn record_result(
    store: &mut ProjectStore,
    run: i64,
    report: &execution::Report,
    closed: bool,
    total: usize,
) -> Result<bool> {
    let complete = closed && report.completed == total && report.stage == "completed";
    if complete {
        store.finish_automation_run(run, false)?;
        store.append_automation_event(
            run,
            0,
            "completed",
            0,
            "info",
            "All selected ranges confirmed",
        )?;
    } else {
        store.update_automation_run(
            run,
            &json!({"status":"paused","current_stage":report.stage,
            "last_error":if closed { "" } else { "Browser or worker outcome requires review" }}),
        )?;
        store.append_automation_event(
            run,
            0,
            &report.stage,
            0,
            "info",
            "Queue paused; review current receipts before resume",
        )?;
    }
    Ok(complete)
}

fn validate_request(req: &Request) -> Result<()> {
    if req.consent != "RUN_REVIEWED_NATIVE_AUTO_QUEUE" || req.run <= 0 || req.first_project <= 0 {
        return Err("explicit reviewed automation admission required".into());
    }
    Ok(())
}

pub(super) fn run(root: &Path, owner: &OsStr, driver: &Path) -> Result<()> {
    let req: Request = request()?;
    validate_request(&req)?;
    let now = local_time(&req.now)?;
    let project = OsString::from(req.first_project.to_string());
    let (session, mut writer) = Session::open(root, owner, &project)?;
    automation_queue::require_no_retained_batch(&root.join("projects.sqlite3"))?;
    let store = writer.workspace_publication_store()?;
    let (state, review) = automation_queue::resume(store, session.owner, req.run, &req.expected)?;
    let rows = review["books"]
        .as_array()
        .ok_or("missing reviewed automation books")?;
    if rows.first().and_then(|row| row["project"].as_i64()) != Some(session.project)
        || rows.iter().any(|row| row["site_user"] != session.site_id)
    {
        return Err("reviewed automation account changed".into());
    }
    if !acknowledge("auto_admit", 0, rows.len())? {
        return terminal(&req, "CANCELLED", &execution::Report::new("review"), true);
    }
    if !execution::actionable(&rows[0]) {
        let stage = rows[0]["phase"].as_str().unwrap_or("review_required");
        journal::checkpoint(store, state.id, session.project, stage, "paused", 0)?;
        drop(writer);
        return terminal(&req, "PAUSED", &execution::Report::new(stage), true);
    }
    let mut report = execution::Report::new("completed");
    let result = session.with_browser(driver, |browser, clock, stop| {
        execution::run(
            store,
            &state,
            &review,
            browser,
            clock,
            stop,
            now,
            &mut report,
        )
    });
    let closed = report.confirmed_close(result);
    let complete = record_result(store, state.id, &report, closed, rows.len())?;
    drop(writer);
    terminal(
        &req,
        if complete { "COMPLETED" } else { "PAUSED" },
        &report,
        closed,
    )
}
