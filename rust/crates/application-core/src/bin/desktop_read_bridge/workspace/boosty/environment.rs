//! Shared isolated Boosty profile and verified workspace lease.
use super::super::super::paths::{directory, ordinary, private_directory};
use fuul_application_core::boosty_publishing::{BoostyBrowserConfig, BoostyProfile};
use fuul_storage_core::{
    project_store::{fixture_write::FixtureWriteSession, ProjectStore},
    Result,
};
use std::{
    fs,
    path::{Path, PathBuf},
    time::SystemTime,
};

pub(super) fn writer(root: &Path) -> Result<FixtureWriteSession> {
    let now = chrono::DateTime::<chrono::Utc>::from(SystemTime::now()).to_rfc3339();
    FixtureWriteSession::open(root, &now)
}

pub(super) fn profiles(root: &Path, create: bool) -> Result<PathBuf> {
    let path = root
        .parent()
        .ok_or("missing workspace parent")?
        .join("fuul-native-boosty-profiles");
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

pub(super) fn native_profile(
    root: &Path,
    store: &ProjectStore,
    account: i64,
) -> Result<BoostyProfile> {
    let row = store.boosty_account(account)?;
    let profile = BoostyProfile::from_row(&row)?;
    let path = profiles(root, false)?.join(format!("boosty_{}", profile.creator()));
    let recorded = row["profile_dir"]
        .as_str()
        .ok_or("missing stored Boosty profile")?;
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
        driver: driver.canonicalize()?,
        chrome: None,
        profiles_root,
        headless: false,
    })
}
