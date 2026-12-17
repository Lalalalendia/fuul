//! Manual account-scoped Rulate login; reuse the original marked browser profiles.
#[path = "rulate_auth/legacy_profiles.rs"]
mod legacy_profiles;
use super::paths::{check, directory, ordinary, private_directory};
use fuul_application_core::{
    browser_runtime::{shared_profile, BrowserConfig, BrowserSession},
    desktop_job_wire::emit,
    rulate_publishing::authenticated_account,
};
use fuul_storage_core::{
    project_store::{desktop_read, fixture_write::FixtureWriteSession},
    Result,
};
use serde_json::json;
use std::{
    ffi::OsStr,
    fs,
    io::{self, Read},
    path::{Path, PathBuf},
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc,
    },
    thread,
    time::{Duration, Instant, SystemTime},
};

fn isolated_directory(path: &Path) -> Result<PathBuf> {
    match fs::symlink_metadata(path) {
        Ok(_) => {}
        Err(error) if error.kind() == io::ErrorKind::NotFound => private_directory(path)?,
        Err(error) => return Err(error.into()),
    }
    let canonical = directory(path)?;
    if canonical != path {
        return Err("redirected browser profile directory".into());
    }
    Ok(canonical)
}

pub(super) fn config(
    root: &Path,
    account: i64,
    login: &str,
    driver: &Path,
    create: bool,
) -> Result<BrowserConfig> {
    if !driver.is_absolute() || !ordinary(driver)?.is_file() {
        return Err("select a trusted absolute ChromeDriver executable".into());
    }
    let profiles = root
        .parent()
        .ok_or("workspace parent missing")?
        .join("fuul-native-rulate-profiles");
    let (profiles, login) = legacy_profiles::select(root, &profiles, account, login, create)?;
    let profiles = if create {
        isolated_directory(&profiles)?
    } else {
        directory(&profiles)?
    };
    let profile = shared_profile(&profiles, account, &login)?;
    if create {
        isolated_directory(&profile)?;
    } else if directory(&profile)? != profile {
        return Err("redirected browser profile directory".into());
    }
    Ok(BrowserConfig {
        driver: driver.canonicalize()?,
        chrome: None,
        profiles_root: profiles,
        account,
        login,
        headless: false,
    })
}

pub(super) fn cancellation() -> Arc<AtomicBool> {
    let stop = Arc::new(AtomicBool::new(false));
    let signal = Arc::clone(&stop);
    thread::spawn(move || {
        let _ = io::stdin().read(&mut [0u8; 1]);
        signal.store(true, Ordering::Release);
    });
    stop
}

fn wait_login(browser: &mut BrowserSession, site_id: i64, stop: &AtomicBool) -> Result<bool> {
    let page = browser.page()?;
    page.navigate("https://tl.rulate.ru/", 25_000)?;
    let start = Instant::now();
    let mut wrong = false;
    while !stop.load(Ordering::Acquire) && start.elapsed() < Duration::from_secs(900) {
        match authenticated_account(page)? {
            Some(id) if id == site_id => return Ok(true),
            Some(_) if !wrong => {
                emit(&json!({"event":"wrong_account"}))?;
                wrong = true;
            }
            None => wrong = false,
            _ => {}
        }
        thread::sleep(Duration::from_millis(500));
    }
    Ok(false)
}

pub(super) fn account_identity(root: &Path, account: i64) -> Result<(String, i64)> {
    let rows = desktop_read::accounts(&root.join("projects.sqlite3"))?;
    let row = rows
        .iter()
        .find(|row| row["id"].as_i64() == Some(account))
        .ok_or("unknown local Rulate account")?;
    let login = row["login"]
        .as_str()
        .filter(|name| !name.trim().is_empty())
        .ok_or("missing account login")?;
    let site_id = row["site_user_id"]
        .as_i64()
        .filter(|id| *id > 0)
        .ok_or("missing Rulate site identity")?;
    Ok((login.to_owned(), site_id))
}

pub(super) fn run(root: &Path, account: &OsStr, driver: &Path) -> Result<()> {
    check(root)?;
    let root = root.canonicalize()?;
    let account: i64 = account.to_str().ok_or("invalid account")?.parse()?;
    if account <= 0 {
        return Err("select a real account".into());
    }
    let stop = cancellation();
    let timestamp = chrono::DateTime::<chrono::Utc>::from(SystemTime::now()).to_rfc3339();
    let mut writer = FixtureWriteSession::open(&root, &timestamp)?;
    let (login, site_id) = account_identity(&root, account)?;
    if stop.load(Ordering::Acquire) {
        return Ok(());
    }
    let config = config(&root, account, &login, driver, true)?;
    let mut browser = BrowserSession::launch(config)?;
    let confirmed = wait_login(&mut browser, site_id, &stop);
    browser.close()?;
    if confirmed? && !stop.load(Ordering::Acquire) {
        writer.confirm_rulate_login(account, &login, site_id)?;
        emit(&json!({"event":"authorized","account":account,"site_user":site_id}))?;
    }
    Ok(())
}
