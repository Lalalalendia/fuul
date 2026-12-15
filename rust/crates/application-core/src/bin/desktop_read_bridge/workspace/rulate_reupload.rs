//! Scoped existing-ID replacement, exact preview and separate explicit admission.
use super::super::{
    paths::{check, directory},
    rulate_job::{identity, request},
    rulate_session::Session,
};
use fuul_application_core::{
    desktop_job_wire::{acknowledge, emit},
    rulate_publishing::{reupload, ReuploadPolicy, RulateBrowser},
};
use fuul_storage_core::{
    project_store::publishing::{preview_reupload, ReuploadRequest},
    Result,
};
use serde::Deserialize;
use serde_json::{json, Value};
use std::{
    ffi::OsStr,
    path::{Path, PathBuf},
    time::{SystemTime, UNIX_EPOCH},
};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    selection: ReuploadRequest,
    expected: String,
    consent: String,
}

pub(super) fn review(root: &Path, owner: &OsStr, project: &OsStr) -> Result<()> {
    check(root)?;
    let selection: ReuploadRequest = request()?;
    emit(&preview_reupload(
        &root.join("projects.sqlite3"),
        identity(project)?,
        identity(owner)?,
        &selection,
    )?)
}

fn backup(root: &Path, project: i64) -> Result<PathBuf> {
    let root = root.canonicalize()?;
    let requested = root.join("db_backups");
    let parent = directory(&requested)?;
    if parent != requested {
        return Err("replacement backup directory differs".into());
    }
    let stamp = SystemTime::now().duration_since(UNIX_EPOCH)?.as_nanos();
    Ok(parent.join(format!(
        "reupload-{project}-{}-{stamp}.json",
        std::process::id()
    )))
}

fn terminal(project: i64, req: &Request, status: &str, result: Value) -> Result<()> {
    emit(
        &json!({"event":"reupload_finished","project":project,"fingerprint":req.expected,
        "status":status,"total":req.selection.ids.len(),"result":result,"worker_closed":true}),
    )
}

pub(super) fn run(root: &Path, owner: &OsStr, project: &OsStr, driver: &Path) -> Result<()> {
    let req: Request = request()?;
    if req.consent != "REUPLOAD_EXISTING_RULATE" {
        return Err("explicit replacement consent required".into());
    }
    let (session, mut writer) = Session::open(root, owner, project)?;
    let store = writer.workspace_publication_store()?;
    let (plan, preview) = store.review_reupload(session.project, session.owner, &req.selection)?;
    if preview["ready"] != true
        || preview["fingerprint"] != req.expected
        || plan.target().site_user != session.site_id
    {
        return Err("replacement review changed or is not ready".into());
    }
    if !acknowledge("reupload", 0, plan.items().len())? {
        return terminal(session.project, &req, "CANCELLED", Value::Null);
    }
    let backup = backup(root, session.project)?;
    let result = session.with_browser(driver, |browser, clock, stop| {
        let mut page =
            RulateBrowser::new(browser.page()?, plan.target().book, session.site_id, stop)?;
        reupload(
            store,
            &mut page,
            clock,
            &plan,
            ReuploadPolicy {
                backup: &backup,
                allow_missing_backup: false,
                delay_seconds: req.selection.delay_seconds,
            },
        )
    })?;
    terminal(session.project, &req, "SETTLED", result)
}
