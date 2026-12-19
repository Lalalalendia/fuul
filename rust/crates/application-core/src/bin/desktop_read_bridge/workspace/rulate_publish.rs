//! Explicit bounded live publication pilot; no implicit network launch.
#[path = "rulate_publish/admission.rs"]
mod admission;
#[path = "rulate_publish/execution.rs"]
mod execution;

use super::super::{
    rulate_job::{local_time, request},
    rulate_session::Session,
};
use admission::{approve, Request};
use fuul_application_core::desktop_job_wire::{acknowledge, emit};
use fuul_storage_core::Result;
use serde_json::{json, Value};
use std::{ffi::OsStr, path::Path};

fn terminal(req: &Request, status: &str, result: Value) -> Result<()> {
    let saved = result["published"].as_u64().unwrap_or(0);
    emit(
        &json!({"event":"finished","job_kind":"publication","status":status,
        "fingerprint":req.expected,"total":req.selection.chapters.len(),"saved":saved,"result":result,
        "transport":"live-rulate","production_authority":false,"worker_closed":true}),
    )
}

pub(super) fn run(root: &Path, owner: &OsStr, project: &OsStr, driver: &Path) -> Result<()> {
    let req: Request = request()?;
    let now = local_time(&req.now)?;
    let (session, mut writer) = Session::open(root, owner, project)?;
    let store = writer.workspace_publication_store()?;
    let plan = approve(store, &req, session.owner, session.project)?;
    if session.site_id != plan.target.site_user {
        return Err("account binding changed".into());
    }
    let options = req.options(store)?;
    if !acknowledge("publish", 0, plan.items.len())? {
        return terminal(&req, "CANCELLED", Value::Null);
    }
    let result = session.with_browser(driver, |browser, clock, stop| {
        execution::execute(store, plan, options, browser, clock, stop, now)
    })?;
    terminal(&req, "SETTLED", result)
}
