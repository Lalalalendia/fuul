//! Read-only browser lifetime, isolated from the local settlement authority.
use crate::workspace::rulate_auth::{account_identity, config};
use fuul_application_core::{
    browser_runtime::BrowserSession,
    erolate_catalog::{self, Observation},
};
use fuul_storage_core::Result;
use std::path::Path;

pub(super) fn read(root: &Path, owner: i64, user: i64, driver: &Path) -> Result<Observation> {
    let (login, _) = account_identity(root, owner)?;
    let config = config(root, owner, &login, driver, false)?;
    let mut browser = BrowserSession::launch(config)?;
    let read = erolate_catalog::read(browser.page()?, user);
    browser.close()?;
    Ok(read?)
}
