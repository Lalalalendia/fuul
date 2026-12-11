//! Bind the saved Boosty profile to its legacy lock owner; no cookie copying.
use super::page::BrowserResult;
use crate::browser_runtime::{BrowserConfig, BrowserSession};
use serde_json::Value;
use std::path::{Path, PathBuf};

const OWNER_OFFSET: i64 = 20_000_000;
const HOME: &str = "https://boosty.to/";

pub struct BoostyBrowserConfig {
    pub driver: PathBuf,
    pub chrome: Option<PathBuf>,
    /// Explicitly approved directory containing the existing stored profile.
    pub profiles_root: PathBuf,
    pub headless: bool,
}

#[derive(Clone, Debug)]
pub struct BoostyProfile {
    account: i64,
    owner: i64,
    creator: String,
    path: PathBuf,
}

pub(super) fn owner_id(account: i64) -> BrowserResult<i64> {
    if account <= 0 {
        return Err("invalid Boosty account ID".into());
    }
    account
        .checked_add(OWNER_OFFSET)
        .ok_or("Boosty browser owner ID overflow".into())
}

fn creator_slug(row: &Value) -> BrowserResult<String> {
    let slug = row["creator_slug"]
        .as_str()
        .ok_or("missing Boosty creator")?;
    if slug.is_empty()
        || !slug
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
    {
        return Err("invalid Boosty creator".into());
    }
    Ok(slug.to_owned())
}

fn approved_path(path: &Path, root: &Path) -> BrowserResult<PathBuf> {
    if !path.is_absolute() || !root.is_absolute() || !path.is_dir() || !root.is_dir() {
        return Err("existing absolute Boosty profile and approved root required".into());
    }
    if std::fs::symlink_metadata(path)
        .map_err(|_| "Boosty profile unavailable")?
        .file_type()
        .is_symlink()
    {
        return Err("symlinked Boosty profile refused".into());
    }
    let root = root
        .canonicalize()
        .map_err(|_| "invalid approved profile root")?;
    let canonical = path
        .canonicalize()
        .map_err(|_| "invalid existing Boosty profile")?;
    if canonical == root || !canonical.starts_with(&root) {
        return Err("Boosty profile outside approved root".into());
    }
    Ok(canonical)
}

impl BoostyProfile {
    /// Use the original account row. Never derive a replacement directory
    /// from a new account name or assume stored auth_status proves identity.
    pub fn from_row(row: &Value) -> BrowserResult<Self> {
        let account = row["id"].as_i64().ok_or("missing Boosty account ID")?;
        let owner = owner_id(account)?;
        let creator = creator_slug(row)?;
        let path = PathBuf::from(
            row["profile_dir"]
                .as_str()
                .filter(|s| !s.trim().is_empty())
                .ok_or("missing Boosty profile directory")?,
        );
        if !path.is_absolute() {
            return Err("relative Boosty profile directory refused".into());
        }
        Ok(Self {
            account,
            owner,
            creator,
            path,
        })
    }

    pub fn account(&self) -> i64 {
        self.account
    }

    pub fn creator(&self) -> &str {
        &self.creator
    }

    pub fn launch(&self, config: BoostyBrowserConfig) -> BrowserResult<BrowserSession> {
        let path = approved_path(&self.path, &config.profiles_root)?;
        BrowserSession::launch_existing(
            BrowserConfig {
                driver: config.driver,
                chrome: config.chrome,
                profiles_root: config.profiles_root,
                account: self.owner,
                login: self.creator.clone(),
                headless: config.headless,
            },
            &path,
        )
    }

    /// Caller owns the session and closes it after the user logs in.
    /// No scripted login, credential extraction or repeated navigation.
    pub fn open_manual(&self, mut config: BoostyBrowserConfig) -> BrowserResult<BrowserSession> {
        config.headless = false;
        let mut session = self.launch(config)?;
        session.page()?.navigate(HOME, 60_000)?;
        Ok(session)
    }
}

#[cfg(test)]
mod tests;
