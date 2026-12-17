//! Review an observed catalog, close the browser, then acquire the local writer.
use super::{
    paths::check,
    rulate_auth::{account_identity, config},
    rulate_job::{identity, request},
};
use fuul_application_core::{
    browser_runtime::BrowserSession,
    desktop_job_wire::{acknowledge, emit},
    erolate_catalog::{self, Observation},
};
use fuul_storage_core::{
    project_store::{erolate, fixture_write::FixtureWriteSession},
    Result,
};
use serde::Deserialize;
use serde_json::{json, Value};
use std::{
    collections::BTreeSet,
    ffi::OsStr,
    io::{self, BufRead, Read},
    path::Path,
    time::SystemTime,
};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    consent: String,
    link: i64,
    user: i64,
    expected: String,
}

fn observed(root: &Path, owner: i64, user: i64, driver: &Path) -> Result<Observation> {
    let (login, _) = account_identity(root, owner)?;
    let config = config(root, owner, &login, driver, false)?;
    let mut browser = BrowserSession::launch(config)?;
    let read = erolate_catalog::read(browser.page()?, user);
    browser.close()?;
    Ok(read?)
}

fn mode() -> Result<Option<bool>> {
    let mut bytes = Vec::new();
    io::stdin().lock().take(32).read_until(b'\n', &mut bytes)?;
    match bytes.as_slice() {
        b"merge\n" | b"merge\r\n" => Ok(Some(false)),
        b"complete\n" | b"complete\r\n" => Ok(Some(true)),
        b"cancel\n" | b"cancel\r\n" | b"" => Ok(None),
        _ => Err("invalid Erolate catalog approval".into()),
    }
}

fn missing(before: &Value, observation: &Observation) -> Result<Vec<Value>> {
    let found: BTreeSet<_> = observation.books.iter().map(|book| book.book_id).collect();
    let rows = before["books"].as_array().ok_or("missing local catalog")?;
    Ok(rows
        .iter()
        .filter(|row| row["active"] == 1 && !found.contains(&row["book_id"].as_i64().unwrap_or(0)))
        .cloned()
        .collect())
}

fn cancelled(owner: i64, link: i64, observed: bool) -> Result<()> {
    emit(&json!({
        "event":"erolate_catalog_finished","status":"CANCELLED","account":owner,
        "link":link,"observed":observed,"remote_writes":0,"persisted":false
    }))
}

fn settle(
    root: &Path,
    owner: i64,
    req: &Request,
    before: &Value,
    observation: Observation,
) -> Result<()> {
    let absent = missing(before, &observation)?;
    emit(&json!({
        "event":"erolate_catalog_review","account":owner,"link":req.link,"user":req.user,
        "books":observation.books,"missing":absent,"complete_allowed":!observation.paging,
        "browser_closed":true,"remote_writes":0
    }))?;
    let Some(complete) = mode()? else {
        return cancelled(owner, req.link, true);
    };
    if complete && observation.paging {
        return Err("paginated catalog cannot replace local snapshot".into());
    }
    let timestamp = chrono::DateTime::<chrono::Utc>::from(SystemTime::now()).to_rfc3339();
    let mut writer = FixtureWriteSession::open(root, &timestamp)?;
    let result = writer.settle_erolate_catalog(
        owner,
        req.link,
        before["fingerprint"]
            .as_str()
            .ok_or("missing catalog fingerprint")?,
        &observation.books,
        complete,
    )?;
    drop(writer);
    emit(&json!({
        "event":"erolate_catalog_finished","status":result["status"],"account":owner,
        "link":req.link,"count":result["count"],"complete":complete,
        "observed":true,"remote_writes":0,"persisted":true
    }))
}

pub(super) fn run(root: &Path, account: &OsStr, driver: &Path) -> Result<()> {
    let req: Request = request()?;
    if req.consent != "READ_REVIEWED_EROLATE_CATALOG" || req.link <= 0 || req.user <= 0 {
        return Err("explicit Erolate catalog approval required".into());
    }
    check(root)?;
    let root = root.canonicalize()?;
    let owner = identity(account)?;
    let before = erolate::sync_review(&root, owner, req.link)?;
    if before["link"]["erolate_user_id"] != req.user || before["catalog_revision"] != req.expected {
        return Err("Erolate link or catalog changed since selection".into());
    }
    if !acknowledge("erolate_catalog_admit", 0, 1)? {
        return cancelled(owner, req.link, false);
    }
    let observation = observed(&root, owner, req.user, driver)?;
    settle(&root, owner, &req, &before, observation)
}
