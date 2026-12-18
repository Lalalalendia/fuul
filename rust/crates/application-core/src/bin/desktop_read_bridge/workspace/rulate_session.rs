//! Shared account-bound workspace admission and owned browser lifetime.
use super::{
    paths::check,
    rulate_auth::{account_identity, cancellation, config},
    rulate_job::{identity, Clock},
};
use fuul_application_core::{
    browser_runtime::BrowserSession, rulate_publishing::authenticated_account,
};
use fuul_storage_core::{project_store::fixture_write::FixtureWriteSession, Result};
use std::{
    ffi::OsStr,
    path::{Path, PathBuf},
    sync::{atomic::Ordering, Arc},
    thread,
    time::{Duration, Instant, SystemTime},
};

/// Only positive live proof of the exact Rulate account grants admission.
/// A missing identity is not proof of logout: challenge pages and changed
/// site markup can also hide the authenticated menu.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum AuthFailure {
    ProfileUnavailable,
    BrowserUnavailable,
    CheckUnavailable,
    IdentityUnconfirmed,
    WrongAccount,
    Cancelled,
}

impl AuthFailure {
    pub(super) fn code(self) -> &'static str {
        match self {
            Self::ProfileUnavailable => "PROFILE_UNAVAILABLE",
            Self::BrowserUnavailable => "BROWSER_UNAVAILABLE",
            Self::CheckUnavailable => "AUTH_CHECK_UNAVAILABLE",
            Self::IdentityUnconfirmed => "AUTH_REQUIRED",
            Self::WrongAccount => "WRONG_ACCOUNT",
            Self::Cancelled => "CANCELLED",
        }
    }
}

impl std::fmt::Display for AuthFailure {
    fn fmt(&self, out: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        out.write_str(self.code())
    }
}

impl std::error::Error for AuthFailure {}

fn await_identity(
    expected: i64,
    mut observe: impl FnMut() -> Result<Option<i64>>,
    stop: &dyn Fn() -> bool,
    budget: Duration,
) -> Result<()> {
    let started = Instant::now();
    loop {
        if stop() {
            return Err(AuthFailure::Cancelled.into());
        }
        let observed = observe().map_err(|_| AuthFailure::CheckUnavailable)?;
        if stop() {
            return Err(AuthFailure::Cancelled.into());
        }
        match observed {
            Some(id) if id == expected => return Ok(()),
            Some(_) => return Err(AuthFailure::WrongAccount.into()),
            None if started.elapsed() >= budget => {
                return Err(AuthFailure::IdentityUnconfirmed.into());
            }
            None => thread::sleep(Duration::from_millis(200)),
        }
    }
}

fn authorized_operation<T>(
    authorize: impl FnOnce() -> Result<()>,
    operation: impl FnOnce() -> Result<T>,
) -> Result<T> {
    authorize()?;
    operation()
}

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
        let project = identity(project)?;
        let (mut session, writer) = Self::open_account(root, owner)?;
        session.project = project;
        Ok((session, writer))
    }

    pub(super) fn open_account(
        root: &Path,
        owner: &OsStr,
    ) -> Result<(Self, FixtureWriteSession)> {
        check(root)?;
        let root = root.canonicalize()?;
        let owner = identity(owner)?;
        let timestamp = chrono::DateTime::<chrono::Utc>::from(SystemTime::now()).to_rfc3339();
        let writer = FixtureWriteSession::open(&root, &timestamp)?;
        let (login, site_id) = account_identity(&root, owner)?;
        Ok((
            Self {
                root,
                owner,
                project: 0,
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
        let config = config(&self.root, self.owner, &self.login, driver, false)
            .map_err(|_| AuthFailure::ProfileUnavailable)?;
        if stop_check() {
            return Err(AuthFailure::Cancelled.into());
        }
        let mut browser =
            BrowserSession::launch_saved(config).map_err(|_| AuthFailure::BrowserUnavailable)?;
        let checked = self.authorize(&mut browser, &stop_check);
        let result = authorized_operation(
            || checked,
            || operation(&mut browser, &mut clock, &stop_check),
        );
        browser.close()?;
        result
    }

    fn authorize(&self, browser: &mut BrowserSession, stop: &dyn Fn() -> bool) -> Result<()> {
        if stop() {
            return Err(AuthFailure::Cancelled.into());
        }
        let page = browser
            .page()
            .map_err(|_| AuthFailure::BrowserUnavailable)?;
        // Start on the homepage. No selected book, chapter, ad, or editor
        // is opened until the authenticated account ID has matched.
        page.navigate("https://tl.rulate.ru/", 25_000)
            .map_err(|_| AuthFailure::CheckUnavailable)?;
        await_identity(
            self.site_id,
            || authenticated_account(page).map_err(Into::into),
            stop,
            Duration::from_secs(8),
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::Cell;

    #[test]
    fn guest_wrong_account_unavailable_and_cancelled_never_run_work() {
        for (observed, expected) in [
            (None, AuthFailure::IdentityUnconfirmed),
            (Some(99), AuthFailure::WrongAccount),
        ] {
            let count = Cell::new(0);
            let result = authorized_operation(
                || await_identity(42, || Ok(observed), &|| false, Duration::ZERO),
                || {
                    count.set(count.get() + 1);
                    Ok(())
                },
            );
            assert_eq!(
                result.unwrap_err().downcast_ref::<AuthFailure>(),
                Some(&expected)
            );
            assert_eq!(count.get(), 0);
        }
        let error = await_identity(
            42,
            || Err("fixture network".into()),
            &|| false,
            Duration::ZERO,
        )
        .unwrap_err();
        assert_eq!(
            error.downcast_ref::<AuthFailure>(),
            Some(&AuthFailure::CheckUnavailable)
        );
        let error = await_identity(
            42,
            || panic!("cancelled before lookup"),
            &|| true,
            Duration::ZERO,
        )
        .unwrap_err();
        assert_eq!(
            error.downcast_ref::<AuthFailure>(),
            Some(&AuthFailure::Cancelled)
        );
    }

    #[test]
    fn only_exact_live_identity_runs_operation() {
        let result = authorized_operation(
            || await_identity(42, || Ok(Some(42)), &|| false, Duration::ZERO),
            || Ok("admitted"),
        );
        assert_eq!(result.unwrap(), "admitted");
        println!("PASS Rulate exact account gate; guests and other accounts cannot enter jobs");
    }
}
