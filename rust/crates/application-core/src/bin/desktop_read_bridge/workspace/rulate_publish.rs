//! Explicit bounded live publication pilot; no implicit network launch.
#[path = "rulate_publish/admission.rs"]
mod admission;
#[path = "rulate_publish/execution.rs"]
mod execution;

use super::{
    paths::check,
    rulate_auth::{account_identity, cancellation, config},
    rulate_job::{identity, local_time, request, Clock},
};
use admission::{approve, Request};
use fuul_application_core::{
    browser_runtime::BrowserSession,
    desktop_job_wire::{acknowledge, emit},
    rulate_publishing::PublishPolicy,
};
use fuul_storage_core::{project_store::fixture_write::FixtureWriteSession, Result};
use serde_json::{json, Value};
use std::{
    ffi::OsStr,
    path::Path,
    sync::{atomic::Ordering, Arc},
    time::SystemTime,
};

fn terminal(req: &Request, status: &str, result: Value) -> Result<()> {
    let saved = result["published"].as_u64().unwrap_or(0);
    emit(
        &json!({"event":"finished","job_kind":"publication","status":status,
        "fingerprint":req.expected,"total":req.selection.chapters.len(),"saved":saved,"result":result,
        "transport":"live-rulate","production_authority":false,"worker_closed":true}),
    )
}

pub(super) fn run(root: &Path, owner: &OsStr, project: &OsStr, driver: &Path) -> Result<()> {
    check(root)?;
    let root = root.canonicalize()?;
    let (owner, project) = (identity(owner)?, identity(project)?);
    let req: Request = request()?;
    let now = local_time(&req.now)?;
    let timestamp = chrono::DateTime::<chrono::Utc>::from(SystemTime::now()).to_rfc3339();
    let mut writer = FixtureWriteSession::open(&root, &timestamp)?;
    let (login, site_id) = account_identity(&root, owner)?;
    let store = writer.workspace_publication_store()?;
    let plan = approve(store, &req, owner, project)?;
    if site_id != plan.target.site_user {
        return Err("account binding changed".into());
    }
    if !acknowledge("publish", 0, plan.items.len())? {
        return terminal(&req, "CANCELLED", Value::Null);
    }
    let stop = cancellation();
    let mut browser = BrowserSession::launch(config(&root, owner, &login, driver, false)?)?;
    let stop_check = || stop.load(Ordering::Acquire);
    let mut clock = Clock::new(Arc::clone(&stop));
    let policy = PublishPolicy {
        allow_gaps: req.selection.allow_gaps,
        delay_seconds: req.selection.delay_seconds,
        spread_seconds: 0.0,
    };
    let result = execution::execute(
        store,
        plan,
        policy,
        &mut browser,
        &mut clock,
        &stop_check,
        now,
    );
    browser.close()?;
    terminal(&req, "SETTLED", result?)
}
