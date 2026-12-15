//! Local onboarding and manual visible login. Never infer authorization from a window.
use super::super::{
    paths::{directory, ordinary, private_directory},
    rulate_auth::cancellation,
    rulate_job::request,
};
use fuul_application_core::{
    boosty_publishing::{create_boosty_profile, replace_boosty_profile, BoostyBrowserConfig, BoostyProfile},
    desktop_job_wire::{acknowledge, emit},
};
use fuul_storage_core::{
    project_store::{boosty::workspace_accounts, fixture_write::FixtureWriteSession, ProjectStore},
    Result,
};
use serde::Deserialize;
use serde_json::{json, Value};
use std::{
    fs,
    path::{Path, PathBuf},
    sync::atomic::Ordering,
    time::{Duration, Instant, SystemTime},
};

pub(super) fn writer(root: &Path) -> Result<FixtureWriteSession> {
    let now = chrono::DateTime::<chrono::Utc>::from(SystemTime::now()).to_rfc3339();
    FixtureWriteSession::open(root, &now)
}

fn profiles(root: &Path, create: bool) -> Result<PathBuf> {
    let path = root.parent().ok_or("missing workspace parent")?.join("fuul-native-boosty-profiles");
    match fs::symlink_metadata(&path) {
        Ok(_) => {
            if directory(&path)? != path {
                return Err("redirected Boosty profile root".into());
            }
        }
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
            if create {
                private_directory(&path)?;
            }
        }
        Err(error) => return Err(error.into()),
    }
    Ok(path)
}

#[derive(Deserialize)]
#[serde(tag = "action", rename_all = "snake_case", deny_unknown_fields)]
enum Request {
    List,
    Create { creator: String, consent: String },
    Replace { account: i64, creator: String, expected: String, consent: String },
}

pub(super) fn run(root: &Path) -> Result<()> {
    match request::<Request>()? {
        Request::List => emit(&workspace_accounts(&root.join("projects.sqlite3"), &profiles(root, false)?)?),
        Request::Create { creator, consent } => {
            if consent != "CREATE_NATIVE_BOOSTY_PROFILE" {
                return Err("explicit new profile consent required".into());
            }
            let mut writer = writer(root)?;
            let id = create_boosty_profile(writer.workspace_publication_store()?, &profiles(root, true)?, &creator)?;
            drop(writer);
            emit(&json!({"status":"PROFILE_CREATED","account":id}))
        }
        Request::Replace { account, creator, expected, consent } => {
            if consent != "REPLACE_WITH_FRESH_BOOSTY_PROFILE" {
                return Err("explicit separate profile consent required".into());
            }
            let mut writer = writer(root)?;
            replace_boosty_profile(writer.workspace_publication_store()?, &profiles(root, true)?,
                account, &creator, &expected)?;
            drop(writer);
            emit(&json!({"status":"PROFILE_CREATED","account":account}))
        }
    }
}

pub(super) fn native_profile(root: &Path, store: &ProjectStore, account: i64) -> Result<BoostyProfile> {
    let row = store.boosty_account(account)?;
    let profile = BoostyProfile::from_row(&row)?;
    let path = profiles(root, false)?.join(format!("boosty_{}",profile.creator()));
    let recorded = row["profile_dir"].as_str().ok_or("missing stored Boosty profile")?;
    if Path::new(recorded) != path || directory(&path)? != path {
        return Err("create an isolated native Boosty profile first".into());
    }
    Ok(profile)
}

pub(super) fn config(root: &Path, driver: &Path) -> Result<BoostyBrowserConfig> {
    if !driver.is_absolute() || !ordinary(driver)?.is_file() {
        return Err("select a trusted ChromeDriver executable".into());
    }
    let profiles_root = profiles(root, false)?;
    if directory(&profiles_root)? != profiles_root {
        return Err("redirected Boosty profile root".into());
    }
    Ok(BoostyBrowserConfig {
        driver:driver.canonicalize()?, chrome:None, profiles_root, headless:false,
    })
}

pub(super) fn terminal(action: &str, account: i64, status: &str, result: Value) -> Result<()> {
    emit(&json!({"event":"boosty_finished","action":action,"account":account,
        "status":status,"result":result,"worker_closed":true}))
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
    let mut writer = writer(root)?;
    let profile = native_profile(root, writer.workspace_publication_store()?, account)?;
    if !acknowledge("boosty_admit", 0, 1)? {
        return terminal("profile",account,"CANCELLED",Value::Null);
    }
    let stop = cancellation();
    if stop.load(Ordering::Acquire) {
        return terminal("profile",account,"CANCELLED",Value::Null);
    }
    let mut session = profile.open_manual(config(root, driver)?)?;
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
    terminal("profile",account,"PROFILE_CLOSED",json!({"authorization_verified":false}))
}
