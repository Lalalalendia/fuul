//! Provider admission and durable one-shot transport; no project import.
use super::super::{config::ConfigFile, guard, recovery::PreparedMissing};
use crate::{debt_dispatch::repair_settings, types::Request};
use fuul_provider_core::transport::Cancellation;
use fuul_storage_core::Result;
use serde_json::{json, Value};
use std::path::Path;

pub(super) async fn send(
    root: &Path,
    config: &ConfigFile,
    prepared: &PreparedMissing,
    record: &Value,
) -> Result<(bool, Value)> {
    let pack = prepared.require_pack()?;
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
        .lease_key_hash(config.key_hash())?
        .ok_or("no approved repair key available")?;
    let cancel = Cancellation::default();
    let drain = Cancellation::default();
    guard::write_once(&fence, record)?;
    let execution = lease
        .execute(
            Request {
                model_id: &config.model_id,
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
    Ok((complete, reply))
}
