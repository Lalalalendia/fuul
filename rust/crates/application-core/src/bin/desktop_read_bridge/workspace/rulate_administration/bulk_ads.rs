//! Reviewed multi-book advertising, with a single admitted Chrome session.
#[path = "bulk_ads/runner.rs"]
mod runner;
use super::super::{
    paths::check,
    rulate_job::{identity, request},
    rulate_session::Session,
};
use fuul_application_core::desktop_job_wire::{acknowledge, emit};
use fuul_storage_core::{
    project_store::advertising::{preview_bulk_ads, BulkAdRequest},
    Result,
};
use serde::Deserialize;
use serde_json::{json, Value};
use std::{ffi::OsStr, path::Path};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    selection: BulkAdRequest,
    expected: String,
    consent: String,
}

pub(super) fn review(root: &Path, owner: &OsStr) -> Result<()> {
    check(root)?;
    let selection: BulkAdRequest = request()?;
    emit(&preview_bulk_ads(
        &root.join("projects.sqlite3"),
        identity(owner)?,
        &selection,
    )?)
}

fn terminal(req: &Request, state: &str, total: usize, result: Value) -> Result<()> {
    emit(
        &json!({"event":"ads_finished","project":0,"fingerprint":req.expected,
        "status":state,"total":total,"result":result,"worker_closed":true}),
    )
}

pub(super) fn run(root: &Path, owner: &OsStr, driver: &Path) -> Result<()> {
    let req: Request = request()?;
    if req.consent != "APPLY_BULK_RULATE_ADS" {
        return Err("explicit bulk advertisement consent required".into());
    }
    let (session, mut writer) = Session::open_account(root, owner)?;
    let store = writer.workspace_publication_store()?;
    let (tasks, preview) = store.review_bulk_ads(session.owner, &req.selection)?;
    if preview["fingerprint"] != req.expected
        || preview["site_user"] != session.site_id
        || tasks
            .iter()
            .any(|t| t.account() != session.owner || t.site_user() != session.site_id)
    {
        return Err("bulk advertisement review changed".into());
    }
    let total = tasks.len();
    if !acknowledge("ads", 0, total)? {
        return terminal(&req, "CANCELLED", total, Value::Null);
    }
    let result = session.with_browser(driver, |browser, clock, stop| {
        runner::execute(
            store,
            browser.page()?,
            clock,
            stop,
            &tasks,
            session.site_id,
            req.selection.delay_seconds,
        )
    })?;
    terminal(&req, "SETTLED", total, result)
}
