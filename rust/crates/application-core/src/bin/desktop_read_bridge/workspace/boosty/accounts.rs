//! Local onboarding and manual visible login. Never infer authorization from a window.
use super::super::super::{rulate_auth::cancellation, rulate_job::request};
use super::environment;
use fuul_application_core::{
    boosty_publishing::{create_boosty_profile, replace_boosty_profile},
    desktop_job_wire::{acknowledge, emit},
};
use fuul_storage_core::{project_store::boosty::workspace_accounts, Result};
use serde::Deserialize;
use serde_json::{json, Value};
use std::{
    path::Path,
    sync::atomic::Ordering,
    time::{Duration, Instant},
};

#[derive(Deserialize)]
#[serde(tag = "action", rename_all = "snake_case", deny_unknown_fields)]
enum Request {
    List,
    Create {
        creator: String,
        consent: String,
    },
    Replace {
        account: i64,
        creator: String,
        expected: String,
        consent: String,
    },
}

pub(super) fn run(root: &Path) -> Result<()> {
    match request::<Request>()? {
        Request::List => emit(&workspace_accounts(
            &root.join("projects.sqlite3"),
            &environment::profiles(root, false)?,
        )?),
        Request::Create { creator, consent } => {
            if consent != "CREATE_NATIVE_BOOSTY_PROFILE" {
                return Err("explicit new profile consent required".into());
            }
            let mut writer = environment::writer(root)?;
            let id = create_boosty_profile(
                writer.workspace_publication_store()?,
                &environment::profiles(root, true)?,
                &creator,
            )?;
            drop(writer);
            emit(&json!({"status":"PROFILE_CREATED","account":id}))
        }
        Request::Replace {
            account,
            creator,
            expected,
            consent,
        } => {
            if consent != "REPLACE_WITH_FRESH_BOOSTY_PROFILE" {
                return Err("explicit separate profile consent required".into());
            }
            let mut writer = environment::writer(root)?;
            replace_boosty_profile(
                writer.workspace_publication_store()?,
                &environment::profiles(root, true)?,
                account,
                &creator,
                &expected,
            )?;
            drop(writer);
            emit(&json!({"status":"PROFILE_CREATED","account":account}))
        }
    }
}

pub(super) fn terminal(action: &str, account: i64, status: &str, result: Value) -> Result<()> {
    emit(
        &json!({"event":"boosty_finished","action":action,"account":account,
        "status":status,"result":result,"worker_closed":true}),
    )
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Manual {
    consent: String,
}

pub(super) fn manual(root: &Path, account: i64, driver: &Path) -> Result<()> {
    if request::<Manual>()?.consent != "OPEN_BOOSTY_PROFILE_ONLY" {
        return Err("explicit manual profile consent required".into());
    }
    let mut writer = environment::writer(root)?;
    let profile =
        environment::native_profile(root, writer.workspace_publication_store()?, account)?;
    if !acknowledge("boosty_admit", 0, 1)? {
        return terminal("profile", account, "CANCELLED", Value::Null);
    }
    let stop = cancellation();
    if stop.load(Ordering::Acquire) {
        return terminal("profile", account, "CANCELLED", Value::Null);
    }
    let mut session = profile.open_manual(environment::config(root, driver)?)?;
    emit(&json!({"event":"boosty_profile_open","account":account}))?;
    let start = Instant::now();
    while !stop.load(Ordering::Acquire) && start.elapsed() < Duration::from_secs(900) {
        if session.page()?.window_count().unwrap_or(0) == 0 {
            break;
        }
        std::thread::sleep(Duration::from_millis(250));
    }
    session.close()?;
    drop(writer);
    terminal(
        "profile",
        account,
        "PROFILE_CLOSED",
        json!({"authorization_verified":false}),
    )
}
