//! Reviewed current chapter IDs, one accountable browser and explicit admission.
use super::super::{
    paths::check,
    rulate_job::{identity, request},
    rulate_session::Session,
};
use fuul_application_core::{
    desktop_job_wire::{acknowledge, emit},
    rulate_publishing::{ads::maintain, RulateBrowser},
};
use fuul_storage_core::{
    project_store::advertising::{preview_ad_maintenance, AdMaintenanceRequest},
    Result,
};
use serde::Deserialize;
use serde_json::{json, Value};
use std::{ffi::OsStr, path::Path};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    selection: AdMaintenanceRequest,
    expected: String,
    consent: String,
}

pub(super) fn review(root: &Path, owner: &OsStr, project: &OsStr) -> Result<()> {
    check(root)?;
    let selection: AdMaintenanceRequest = request()?;
    emit(&preview_ad_maintenance(
        &root.join("projects.sqlite3"),
        identity(owner)?,
        identity(project)?,
        &selection,
    )?)
}

fn terminal(project: i64, req: &Request, status: &str, total: usize, result: Value) -> Result<()> {
    emit(
        &json!({"event":"ads_finished","project":project,"fingerprint":req.expected,
        "status":status,"total":total,"result":result,"worker_closed":true}),
    )
}

pub(super) fn run(root: &Path, owner: &OsStr, project: &OsStr, driver: &Path) -> Result<()> {
    let req: Request = request()?;
    if req.consent != "APPLY_EXISTING_RULATE_ADS" {
        return Err("explicit advertisement maintenance consent required".into());
    }
    let (session, mut writer) = Session::open(root, owner, project)?;
    let store = writer.workspace_publication_store()?;
    let (tasks, preview) =
        store.review_ad_maintenance(session.owner, session.project, &req.selection)?;
    if preview["fingerprint"] != req.expected || preview["site_user"] != session.site_id {
        return Err("advertisement review changed".into());
    }
    let total = tasks.len();
    let book = tasks[0].book();
    if !acknowledge("ads", 0, total)? {
        return terminal(session.project, &req, "CANCELLED", total, Value::Null);
    }
    let result = session.with_browser(driver, |browser, clock, stop| {
        let mut page = RulateBrowser::new(browser.page()?, book, session.site_id, stop)?;
        maintain(
            store,
            &mut page,
            clock,
            &tasks,
            req.selection.delay_seconds,
            |done| emit(&json!({"event":"progress","done":done,"total":total})),
        )
    })?;
    terminal(session.project, &req, "SETTLED", total, result)
}
