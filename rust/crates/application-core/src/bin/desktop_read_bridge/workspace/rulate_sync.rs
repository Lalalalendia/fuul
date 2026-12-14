//! Read stable remote TOC and update local cache without deletion.
use super::{
    rulate_job::{local_time, request},
    rulate_session::Session,
};
use fuul_application_core::{
    desktop_job_wire::{acknowledge, emit},
    rulate_publishing::{sync::sync_toc, RulateBrowser},
};
use fuul_storage_core::Result;
use serde::Deserialize;
use serde_json::json;
use std::{ffi::OsStr, path::Path};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    now: String,
    consent: String,
}

pub(super) fn run(root: &Path, owner: &OsStr, project: &OsStr, driver: &Path) -> Result<()> {
    let req: Request = request()?;
    let now = local_time(&req.now)?;
    if req.consent != "SYNC_RULATE_TOC_ONLY" {
        return Err("explicit TOC read consent required".into());
    }
    let (session, mut writer) = Session::open(root, owner, project)?;
    let project = session.project;
    let store = writer.workspace_publication_store()?;
    let scope = store.sync_scope(project, session.owner)?;
    if scope.site_user != session.site_id {
        return Err("account binding changed".into());
    }
    if !acknowledge("sync_toc", 0, 1)? {
        return emit(&json!({"event":"sync_finished","status":"CANCELLED","project":project}));
    }
    let result = session.with_browser(driver, |browser, clock, stop| {
        let mut page = RulateBrowser::new(browser.page()?, scope.book, session.site_id, stop)?;
        sync_toc(store, &mut page, clock, &scope, now, false)
    })?;
    emit(&json!({"event":"sync_finished","status":"SETTLED","project":project,"result":result}))
}
