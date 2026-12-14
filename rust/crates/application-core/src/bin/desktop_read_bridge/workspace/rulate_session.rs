//! Shared account-bound workspace admission and owned browser lifetime.
use super::{
    paths::check,
    rulate_auth::{account_identity, cancellation, config},
    rulate_job::{identity, Clock},
};
use fuul_application_core::browser_runtime::BrowserSession;
use fuul_storage_core::{project_store::fixture_write::FixtureWriteSession, Result};
use std::{
    ffi::OsStr,
    path::{Path, PathBuf},
    sync::{atomic::Ordering, Arc},
    time::SystemTime,
};

pub(super) struct Session {
    root: PathBuf,
    pub(super) owner: i64,
    pub(super) project: i64,
    login: String,
    pub(super) site_id: i64,
}

impl Session {
    pub(super) fn open(
        root: &Path,
        owner: &OsStr,
        project: &OsStr,
    ) -> Result<(Self, FixtureWriteSession)> {
        check(root)?;
        let root = root.canonicalize()?;
        let (owner, project) = (identity(owner)?, identity(project)?);
        let timestamp = chrono::DateTime::<chrono::Utc>::from(SystemTime::now()).to_rfc3339();
        let writer = FixtureWriteSession::open(&root, &timestamp)?;
        let (login, site_id) = account_identity(&root, owner)?;
        Ok((
            Self {
                root,
                owner,
                project,
                login,
                site_id,
            },
            writer,
        ))
    }

    /// The caller obtains explicit admission before invoking this method.
    /// Always attempt browser cleanup, even when the operation fails.
    pub(super) fn with_browser<T>(
        &self,
        driver: &Path,
        operation: impl FnOnce(&mut BrowserSession, &mut Clock, &dyn Fn() -> bool) -> Result<T>,
    ) -> Result<T> {
        let stop = cancellation();
        let stop_check = || stop.load(Ordering::Acquire);
        let mut clock = Clock::new(Arc::clone(&stop));
        let config = config(&self.root, self.owner, &self.login, driver, false)?;
        if stop_check() {
            return Err("Rulate operation cancelled before browser startup".into());
        }
        let mut browser = BrowserSession::launch(config)?;
        let result = operation(&mut browser, &mut clock, &stop_check);
        browser.close()?;
        result
    }
}
