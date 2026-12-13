//! Send at most one separately confirmed, strictly missing-only request.
use super::super::{
    config::ConfigFile,
    guard, missing,
    recovery::{prepare_missing, RecoveryScope},
};
use super::contract::{intent, RepairApproval};
use crate::{debt_dispatch::repair_settings, types::Request};
use fuul_provider_core::transport::Cancellation;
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
    let workspace = prepared.job.workspace();
    let fence = workspace.join("repair_intent.json");
    if guard::read_optional(&fence)?.is_some() {
        return Err("HOLD: prior repair attempt must be reconciled".into());
    }
    let settings = repair_settings(
        &config.request,
        pack,
        &prepared.glossary.context,
        &config.custom_prompt,
    )?;
    let session = config.open_selected(root)?;
    let lease = session
        .lease_key_hash(&approval.key_sha256)?
        .ok_or("no approved repair key available")?;
    let cancel = Cancellation::default();
    let drain = Cancellation::default();
    let record = intent(&prepared, &scope, &approval.key_sha256)?;
    guard::write_once(&fence, &record)?;
    let execution = lease
        .execute(
            Request {
                model_id: scope.model,
                settings: &settings,
                role: "missing_repair",
                cancel: &cancel,
                drain: &drain,
            },
            &mut |_| {},
        )
        .await?;
    let outcome = &execution.attempt.outcome;
    let complete = outcome["status"] == "ok";
    let raw = outcome[if complete { "text" } else { "partial_text" }]
        .as_str()
        .unwrap_or("");
    if raw.len() > 262144 {
        return Err("HOLD: oversized repair response".into());
    }
    let reply = json!({"pack_sha256":record["pack_sha256"],"response":raw});
    guard::write_once(
        &workspace.join("repair_response.json"),
        &json!({"intent":record,"complete":complete,"reply":reply}),
    )?;
    let local = prepared.job.publication_input(&prepared.glossary.rows, now).local;
    let preview = if complete {
        missing::preview(prepared.job.queue(), local, pack, &reply, now).ok()
    } else {
        None
    };
    Ok(json!({"status":if preview.is_some() {"REPAIR_RECEIVED"} else {"REPAIR_HELD"},
        "provider_attempts":1,"automatic_retry":false,"preview":preview}))
}
