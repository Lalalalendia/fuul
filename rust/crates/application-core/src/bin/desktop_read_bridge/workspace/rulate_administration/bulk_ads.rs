//! Reviewed multi-book advertising, with a single admitted Chrome session.
use super::super::{
    paths::check,
    rulate_job::{identity, request},
    rulate_session::Session,
};
use fuul_application_core::{
    browser_runtime::WebDriver,
    desktop_job_wire::{acknowledge, emit},
    rulate_publishing::{ads::apply_ad, PublishClock, RulateBrowser},
};
use fuul_storage_core::{
    project_store::{
        advertising::{preview_bulk_ads, AdTask, BulkAdRequest},
        ProjectStore,
    },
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
    emit(&json!({"event":"ads_finished","project":0,"fingerprint":req.expected,
        "status":state,"total":total,"result":result,"worker_closed":true}))
}

fn execute(
    store: &mut ProjectStore,
    page: &mut WebDriver,
    clock: &mut impl PublishClock,
    stop: &dyn Fn() -> bool,
    tasks: &[AdTask],
    site_user: i64,
    delay: f64,
) -> Result<Value> {
    let mut saved = 0usize;
    let mut status = "FINISHED";
    let mut failed = Value::Null;
    for task in tasks {
        if stop() || (saved > 0 && !clock.wait(delay)) || stop() {
            status = "STOPPED";
            break;
        }
        let mut browser = RulateBrowser::new(page, task.book(), site_user, stop)?;
        if let Err(error) = apply_ad(store, &mut browser, task) {
            status = if stop() { "STOPPED" } else { "REVIEW_REQUIRED" };
            failed = json!({"project":task.owner(),"chapter":task.chapter(),
                "error":error.to_string().chars().take(300).collect::<String>()});
            break;
        }
        saved += 1;
        emit(&json!({"event":"progress","done":saved,"total":tasks.len()}))?;
    }
    Ok(json!({"status":status,"saved":saved,"total":tasks.len(),"failed":failed}))
}

pub(super) fn run(root: &Path, owner: &OsStr, driver: &Path) -> Result<()> {
    let req: Request = request()?;
    if req.consent != "APPLY_BULK_RULATE_ADS" {
        return Err("explicit bulk advertisement consent required".into());
    }
    let (session, mut writer) = Session::open_account(root, owner)?;
    let store = writer.workspace_publication_store()?;
    let (tasks, preview) = store.review_bulk_ads(session.owner, &req.selection)?;
    if preview["fingerprint"] != req.expected || preview["site_user"] != session.site_id
        || tasks.iter().any(|t| t.account() != session.owner || t.site_user() != session.site_id)
    {
        return Err("bulk advertisement review changed".into());
    }
    let total = tasks.len();
    if !acknowledge("ads", 0, total)? {
        return terminal(&req, "CANCELLED", total, Value::Null);
    }
    let result = session.with_browser(driver, |browser, clock, stop| {
        execute(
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
