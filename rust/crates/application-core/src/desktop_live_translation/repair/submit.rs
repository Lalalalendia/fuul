//! Send at most one separately confirmed, strictly missing-only request.
use super::super::{
    config::ConfigFile,
    missing,
    recovery::{prepare_missing, RecoveryScope},
};
use super::{
    contract::{intent, RepairApproval},
    transport,
};
use fuul_storage_core::{project_store::fixture_write::FixtureWriteSession, Result};
use serde_json::{json, Value};
use std::path::Path;

pub async fn submit_missing(
    root: &Path,
    writer: &FixtureWriteSession,
    scope: RecoveryScope<'_>,
    approval: &RepairApproval,
    config: Value,
    now: f64,
) -> Result<Value> {
    let prepared = prepare_missing(root, writer, &scope, now)?;
    approval.validate(&prepared.description())?;
    let pack = prepared.require_pack()?;
    let config = ConfigFile::from_value(config, scope.key)?;
    config.verify_job(&prepared.job)?;
    if config.model_id != scope.model || config.key_hash() != approval.key_sha256 {
        return Err("repair model or key differs from approval".into());
    }
    let record = intent(&prepared, &scope, &approval.key_sha256)?;
    let (complete, reply) = transport::send(root, &config, &prepared, &record).await?;
    let local = prepared
        .job
        .publication_input(&prepared.glossary.rows, now)
        .local;
    let preview = if complete {
        missing::preview(prepared.job.queue(), local, pack, &reply, now).ok()
    } else {
        None
    };
    Ok(
        json!({"status":if preview.is_some() {"REPAIR_RECEIVED"} else {"REPAIR_HELD"},
        "provider_attempts":1,"automatic_retry":false,"preview":preview}),
    )
}
