//! Read-only remote Rulate jobs sharing one owner and browser lifetime.
#[path = "rulate_sync/operation.rs"]
mod operation;

use super::{
    rulate_job::{local_time, request},
    rulate_session::Session,
};
use fuul_application_core::desktop_job_wire::{acknowledge, emit};
use fuul_storage_core::Result;
use operation::Request;
use serde_json::json;
use std::{ffi::OsStr, path::Path};

pub(super) fn run(root: &Path, owner: &OsStr, project: &OsStr, driver: &Path) -> Result<()> {
    let req: Request = request()?;
    let now = local_time(&req.now)?;
    let (session, mut writer) = Session::open(root, owner, project)?;
    let project = session.project;
    let store = writer.workspace_publication_store()?;
    let operation = req.prepare(store, session.owner, project, session.site_id)?;
    if !acknowledge("sync_toc", 0, 1)? {
        return emit(&json!({"event":"sync_finished","status":"CANCELLED","project":project}));
    }
    let result = session.with_browser(driver, |browser, clock, stop| {
        operation.execute(store, browser, clock, stop, now)
    })?;
    emit(&json!({"event":"sync_finished","status":"SETTLED","project":project,"result":result}))
}
