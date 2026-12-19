//! Only this adapter has monitor write authority.
use fuul_application_core::desktop_job_wire::{acknowledge, emit};
use fuul_storage_core::{
    project_store::{fixture_write::FixtureWriteSession, workspace_exchange::Scope},
    Result,
};
use serde_json::{json, Value};
use std::{path::Path, time::SystemTime};

pub(super) fn run(
    root: &Path,
    scope: Scope,
    before: &Value,
    observation: Result<Vec<Value>>,
    now: i64,
    hours: i64,
) -> Result<()> {
    if !acknowledge("source_monitor_commit", 1, 1)? {
        return emit(&json!({"status":"CANCELLED","persisted":false}));
    }
    let timestamp = chrono::DateTime::<chrono::Utc>::from(SystemTime::now()).to_rfc3339();
    let mut writer = FixtureWriteSession::open_monitor(root, &timestamp)?;
    let (status, source) = match observation {
        Ok(value) => (
            "SAVED",
            writer.save_source_monitor(scope, before, value, now, hours)?,
        ),
        Err(_) => (
            "RETRY_SCHEDULED",
            writer.save_source_monitor_failure(
                scope,
                before,
                now,
                "TOC request failed or append-only catalog could not be verified",
            )?,
        ),
    };
    drop(writer);
    emit(&json!({"status":status,"source":source,"persisted":true}))
}
