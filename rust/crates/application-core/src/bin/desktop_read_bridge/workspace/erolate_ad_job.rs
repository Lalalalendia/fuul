//! One reviewed Erolate chapter at a time; retained intent is read back only.
use crate::workspace::{rulate_job::request, rulate_session::Session};
use fuul_application_core::{
    desktop_job_wire::{acknowledge, emit},
    rulate_publishing::{
        ads::{apply_erolate, reconcile_erolate},
        RulateBrowser,
    },
};
use fuul_storage_core::Result;
use serde::Deserialize;
use serde_json::{json, Value};
use std::{ffi::OsStr, path::Path};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    consent: String,
    link: i64,
    chapter: i64,
    mode: Option<String>,
    expected: Option<String>,
}

fn terminal(req: &Request, project: i64, status: &str, result: Value) -> Result<()> {
    emit(&json!({
        "event":"erolate_ad_finished","status":status,"link":req.link,
        "project":project,"chapter":req.chapter,"result":result,"worker_closed":true
    }))
}

fn validate(req: &Request, recover: bool) -> Result<()> {
    let expected_consent = if recover {
        "RECONCILE_EROLATE_AD_READ_ONLY"
    } else {
        "APPLY_REVIEWED_EROLATE_AD"
    };
    if req.consent != expected_consent
        || req.link <= 0
        || req.chapter <= 0
        || recover && (req.mode.is_some() || req.expected.is_some())
        || !recover && (req.mode.is_none() || req.expected.is_none())
    {
        return Err("explicit scoped Erolate advertisement consent required".into());
    }
    Ok(())
}

pub(super) fn run(
    root: &Path,
    account: &OsStr,
    project: &OsStr,
    driver: &Path,
    recover: bool,
) -> Result<()> {
    let req: Request = request()?;
    validate(&req, recover)?;
    let (session, mut writer) = Session::open(root, account, project)?;
    let mut write = if recover {
        writer.recover_erolate_ad(session.owner, req.link, session.project, req.chapter)?
    } else {
        writer.prepare_erolate_ad(
            session.owner,
            req.link,
            session.project,
            req.chapter,
            req.mode.as_deref().ok_or("missing reviewed mode")?,
            req.expected
                .as_deref()
                .ok_or("missing reviewed fingerprint")?,
        )?
    };
    if write.site_user() != session.site_id {
        return Err("Erolate authenticated account binding changed".into());
    }
    if !acknowledge("erolate_ad_admit", 0, 1)? {
        return terminal(&req, session.project, "CANCELLED", Value::Null);
    }
    let result = session.with_browser(driver, |browser, _, stop| {
        let mut page = RulateBrowser::new(browser.page()?, write.book(), session.site_id, stop)?;
        if recover {
            reconcile_erolate(&mut page, &mut write)
        } else {
            apply_erolate(&mut page, &mut write)
        }
    })?;
    terminal(&req, session.project, "VERIFIED", result)
}
