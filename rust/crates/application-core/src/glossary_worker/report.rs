//! A returned reply can be persisted repeatedly without starting a new request.
use super::contract::Phase;
use crate::types::{Error, Execution, Result};
use fuul_source_core::glossary_batch::decode_reply;
use fuul_storage_core::queue::{
    glossary::{CanonizationReply, DiscoveryReply},
    Finalization, Queue,
};
use serde_json::{json, Value};

pub struct GlossaryReport {
    owned: Finalization,
    phase: Phase,
    raw: Option<String>,
    partial: bool,
    attempt: Value,
    status: &'static str,
}

fn reply(outcome: &Value) -> (Option<String>, bool, &'static str) {
    if outcome["network_partial"] == true {
        return (None, false, "PROVIDER_STOP");
    }
    let partial = outcome["kind"] == "PARTIAL_GENERATION";
    let key = if outcome["status"] == "ok" {
        "text"
    } else if partial {
        "partial_text"
    } else {
        return (None, false, "PROVIDER_STOP");
    };
    let raw = outcome[key].as_str().unwrap_or("");
    match decode_reply(raw, partial, false) {
        Ok((_, salvaged)) => (Some(raw.to_owned()), salvaged, "GLOSSARY_REPLY_READY"),
        Err(_) => (None, false, "GLOSSARY_INVALID_REPLY"),
    }
}

impl GlossaryReport {
    pub(super) fn empty(owned: Finalization, phase: Phase) -> Self {
        Self {
            owned,
            phase,
            raw: Some("{}".into()),
            partial: false,
            attempt: Value::Null,
            status: "GLOSSARY_REPLY_READY",
        }
    }

    pub(super) fn received(owned: Finalization, phase: Phase, execution: Execution) -> Self {
        let outcome = &execution.attempt.outcome;
        let (raw, partial, status) = reply(outcome);
        let attempt = json!({"model_id":execution.model_id,"http_status":execution.attempt.http_status,
            "status":outcome["status"],"kind":outcome["kind"],"reason":outcome["reason"],
            "network_partial":outcome["network_partial"],"delay_seconds":outcome["delay_seconds"],
            "remaining_before":execution.remaining_before,"remaining_after":execution.remaining_after,
            "key_status_saved":execution.key_status_saved});
        Self {
            owned,
            phase,
            raw,
            partial,
            attempt,
            status,
        }
    }

    pub fn status(&self) -> &str {
        self.status
    }

    pub fn attempt(&self) -> &Value {
        &self.attempt
    }

    /// The queue compares the exact claim (and discovery source) again
    /// inside the local settlement transaction. No provider call here.
    pub fn persist(&self, queue: &Queue, now: f64) -> Result<Value> {
        let Some(raw) = &self.raw else {
            return Ok(json!({"status":self.status,"attempt":self.attempt}));
        };
        let saved = match &self.phase {
            Phase::Discovery {
                source,
                initial,
                non_terms,
                mode,
                batch_size,
            } => queue.settle_glossary_discovery(
                &self.owned,
                source,
                DiscoveryReply {
                    raw,
                    partial: self.partial,
                    network_partial: false,
                    initial,
                    non_terms,
                    mode,
                    canonization_batch_size: *batch_size,
                },
            ),
            Phase::Canonization { force } => queue.settle_glossary_canonization(
                &self.owned,
                CanonizationReply {
                    raw,
                    partial: self.partial,
                    network_partial: false,
                    force: *force,
                    now,
                },
            ),
        }
        .map_err(|_| Error::Storage)?;
        Ok(saved.unwrap_or_else(|| json!({"status":"STALE_OWNER"})))
    }
}

#[cfg(test)]
mod tests {
    use super::reply;
    use serde_json::json;

    #[test]
    fn only_complete_entries_and_non_network_partials_are_accepted() {
        let outcome = json!({"status":"error","kind":"PARTIAL_GENERATION",
            "partial_text":"{\"a\":{},\"b\":"});
        let (raw, partial, status) = reply(&outcome);
        assert!(raw.is_some());
        assert!(partial);
        assert_eq!(status, "GLOSSARY_REPLY_READY");
        let mut network = outcome;
        network["network_partial"] = json!(true);
        assert_eq!(reply(&network).2, "PROVIDER_STOP");
        assert_eq!(
            reply(&json!({"status":"ok","text":"{"})).2,
            "GLOSSARY_INVALID_REPLY"
        );
    }
}
