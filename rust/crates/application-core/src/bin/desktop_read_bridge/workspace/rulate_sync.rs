//! Read stable remote TOC and update local cache without deletion.
use super::{
    paths::check,
    rulate_auth::{account_identity, cancellation, config},
    rulate_job::{identity, local_time, request, Clock},
};
use fuul_application_core::{
    browser_runtime::BrowserSession,
    desktop_job_wire::{acknowledge, emit},
    rulate_publishing::{sync::sync_toc, RulateBrowser},
};
use fuul_storage_core::{project_store::fixture_write::FixtureWriteSession, Result};
use serde::Deserialize;
use serde_json::json;
use std::{
    ffi::OsStr,
    path::Path,
    sync::{atomic::Ordering, Arc},
    time::SystemTime,
};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    now: String,
    consent: String,
}

pub(super) fn run(root: &Path, owner: &OsStr, project: &OsStr, driver: &Path) -> Result<()> {
    check(root)?;
    let root = root.canonicalize()?;
    let (owner, project) = (identity(owner)?, identity(project)?);
    let req: Request = request()?;
    let now = local_time(&req.now)?;
    if req.consent != "SYNC_RULATE_TOC_ONLY" {
        return Err("explicit TOC read consent required".into());
    }
    let timestamp = chrono::DateTime::<chrono::Utc>::from(SystemTime::now()).to_rfc3339();
    let mut writer = FixtureWriteSession::open(&root, &timestamp)?;
    let (login, site_id) = account_identity(&root, owner)?;
    let store = writer.workspace_publication_store()?;
    let scope = store.sync_scope(project, owner)?;
    if scope.site_user != site_id {
        return Err("account binding changed".into());
    }
    if !acknowledge("sync_toc", 0, 1)? {
        return emit(&json!({"event":"sync_finished","status":"CANCELLED","project":project}));
    }
    let stop = cancellation();
    let stop_check = || stop.load(Ordering::Acquire);
    let mut clock = Clock::new(Arc::clone(&stop));
    let mut browser = BrowserSession::launch(config(&root, owner, &login, driver, false)?)?;
    let result = {
        let mut page = RulateBrowser::new(browser.page()?, scope.book, site_id, &stop_check)?;
        sync_toc(store, &mut page, &mut clock, &scope, now, false)
    };
    browser.close()?;
    emit(&json!({"event":"sync_finished","status":"SETTLED","project":project,"result":result?}))
}
