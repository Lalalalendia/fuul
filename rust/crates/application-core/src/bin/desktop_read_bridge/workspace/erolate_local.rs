//! Erolate local management. Never initializes a browser.
use crate::workspace::{
    paths::check,
    rulate_job::{identity, request},
};
use fuul_application_core::desktop_job_wire::emit;
use fuul_storage_core::{
    project_store::{erolate, fixture_write::FixtureWriteSession},
    Result,
};
use std::{ffi::OsStr, path::Path, time::SystemTime};

pub(super) fn run(root: &Path, account: &OsStr) -> Result<()> {
    check(root)?;
    let root = root.canonicalize()?;
    let owner = identity(account)?;
    match request::<erolate::Request>()? {
        erolate::Request::Status { link } => emit(&erolate::status(&root, owner, link)?),
        erolate::Request::AutoPreview { link } => emit(&erolate::preview(&root, owner, link)?),
        erolate::Request::AdPreview {
            link,
            mode,
            projects,
        } => emit(&erolate::ad_preview(&root, owner, link, &mode, &projects)?),
        command => {
            let timestamp = chrono::DateTime::<chrono::Utc>::from(SystemTime::now()).to_rfc3339();
            let mut writer = FixtureWriteSession::open(&root, &timestamp)?;
            let result = writer.edit_erolate(owner, command)?;
            drop(writer);
            emit(&result)
        }
    }
}
