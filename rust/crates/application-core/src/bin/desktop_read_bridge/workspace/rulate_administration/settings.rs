//! Local pool editing never starts a browser or writes to Rulate.
use super::super::{
    paths::check,
    rulate_job::{identity, request},
};
use fuul_application_core::desktop_job_wire::emit;
use fuul_storage_core::{
    project_store::{
        advertising::{preview_ad_settings, AdSettingsPatch},
        fixture_write::FixtureWriteSession,
    },
    Result,
};
use serde::Deserialize;
use serde_json::json;
use std::{ffi::OsStr, path::Path, time::SystemTime};

#[derive(Deserialize)]
#[serde(tag = "action", rename_all = "snake_case", deny_unknown_fields)]
enum Request {
    Read,
    Save {
        expected: String,
        consent: String,
        patch: AdSettingsPatch,
    },
}

pub(super) fn run(root: &Path, owner: &OsStr) -> Result<()> {
    check(root)?;
    let owner = identity(owner)?;
    match request::<Request>()? {
        Request::Read => emit(&preview_ad_settings(&root.join("projects.sqlite3"), owner)?),
        Request::Save {
            expected,
            consent,
            patch,
        } => {
            if consent != "SAVE_LOCAL_AD_SETTINGS" {
                return Err("local advertisement settings consent required".into());
            }
            let now = chrono::DateTime::<chrono::Utc>::from(SystemTime::now()).to_rfc3339();
            let mut writer = FixtureWriteSession::open(&root.canonicalize()?, &now)?;
            let store = writer.workspace_publication_store()?;
            let result = store.save_reviewed_ad_settings(owner, &expected, &patch)?;
            emit(&json!({"status":"SAVED","account":owner,"result":result}))
        }
    }
}
