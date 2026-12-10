//! Captured phase options and exact source hashes for a local-only replay.
use super::contract::Phase;
use crate::types::{Error, Result};
use fuul_storage_core::queue::{glossary::DiscoverySource, Finalization};
use serde_json::{json, Value};

pub(super) fn encode(phase: &Phase, raw: &str, partial: bool, attempt: &Value) -> Value {
    let mut value = match phase {
        Phase::Discovery {
            source,
            initial,
            non_terms,
            mode,
            batch_size,
        } => json!({"phase":"discovery","source_hashes":source.hashes(),
            "initial":initial,"non_terms":non_terms,"mode":mode,"batch_size":batch_size}),
        Phase::Canonization { force } => json!({"phase":"canonization","force":force}),
    };
    value["raw"] = json!(raw);
    value["partial"] = json!(partial);
    value["attempt"] = attempt.clone();
    value
}

pub(super) fn phase(owned: &Finalization, reply: &Value) -> Result<Phase> {
    match reply["phase"].as_str() {
        Some("discovery") => {
            let source = DiscoverySource::load(owned.payload()).map_err(|_| Error::Storage)?;
            if source.hashes() != reply["source_hashes"] {
                return Err(Error::Storage);
            }
            let mode = reply["mode"].as_str().ok_or(Error::Storage)?;
            if !matches!(mode, "supplement" | "update" | "accumulate") {
                return Err(Error::Storage);
            }
            Ok(Phase::Discovery {
                source,
                initial: reply["initial"].as_array().cloned().ok_or(Error::Storage)?,
                non_terms: reply["non_terms"]
                    .as_array()
                    .cloned()
                    .ok_or(Error::Storage)?,
                mode: mode.to_owned(),
                batch_size: reply["batch_size"].as_i64().ok_or(Error::Storage)?,
            })
        }
        Some("canonization") => Ok(Phase::Canonization {
            force: reply["force"].as_bool().ok_or(Error::Storage)?,
        }),
        _ => Err(Error::Storage),
    }
}
