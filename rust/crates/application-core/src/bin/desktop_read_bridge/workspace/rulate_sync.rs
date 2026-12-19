//! Read-only remote Rulate jobs sharing one owner and browser lifetime.
#[path = "rulate_sync/operation.rs"]
mod operation;
#[path = "rulate_sync/selection.rs"]
mod selection;

use super::super::{
    rulate_job::{local_time, request},
    rulate_session::{AuthFailure, Session},
};
use fuul_application_core::{
    desktop_job_wire::{acknowledge, emit},
    rulate_publishing::RulateBrowser,
};
use fuul_storage_core::Result;
use selection::{Mode, Request};
use serde_json::json;
use std::{ffi::OsStr, path::Path, thread, time::Duration};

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
        if matches!(&operation.mode, Mode::Open) {
            if stop() {
                return Err(AuthFailure::Cancelled.into());
            }
            let url = format!("https://tl.rulate.ru/book/{}", operation.scope.book);
            browser.page()?.navigate(&url, 25_000)?;
            emit(&json!({"event":"book_opened","project":project}))?;
            while !stop() {
                thread::sleep(Duration::from_millis(200));
            }
            return Ok(json!({"mode":"open"}));
        }
        let mut page =
            RulateBrowser::new(browser.page()?, operation.scope.book, session.site_id, stop)?;
        operation.execute(store, &mut page, clock, now)
    });
    match result {
        Ok(result) => emit(
            &json!({"event":"sync_finished","status":"SETTLED","project":project,"result":result}),
        ),
        Err(error) => {
            if let Some(reason) = error.downcast_ref::<AuthFailure>() {
                return emit(&json!({"event":"sync_finished","status":"AUTH_BLOCKED",
                    "project":project,"reason":reason.code(),"account":session.owner}));
            }
            Err(error)
        }
    }
}
