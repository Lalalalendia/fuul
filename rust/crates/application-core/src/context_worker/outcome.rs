//! Transport disposition; never salvage network-interrupted responses.
use crate::types::Execution;
use fuul_source_core::chapter_context_wire;
use serde_json::{json, Value};

pub(super) fn reply(execution: &Execution) -> (Option<&str>, bool, &'static str, Value) {
    let v = &execution.attempt.outcome;
    let attempt = json!({"model_id":execution.model_id,"http_status":execution.attempt.http_status,
        "status":v["status"],"kind":v["kind"],"reason":v["reason"],"network_partial":v["network_partial"],
        "delay_seconds":v["delay_seconds"],"remaining_before":execution.remaining_before,
        "remaining_after":execution.remaining_after});
    let partial = v["kind"] == "PARTIAL_GENERATION";
    let network = v["network_partial"] == true
        || matches!(
            v["reason"].as_str(),
            Some(
                "NETWORK_ERROR"
                    | "TRANSPORT_STALLED"
                    | "TRANSPORT_TRUNCATED"
                    | "STREAM_TRUNCATED"
                    | "CONNECTION_RESET"
            )
        );
    if network || (v["status"] != "ok" && !partial) {
        return (None, false, "PROVIDER_STOP", attempt);
    }
    let key = if v["status"] == "ok" {
        "text"
    } else {
        "partial_text"
    };
    let raw = v[key].as_str().unwrap_or("");
    match chapter_context_wire::decode_response(raw, partial, false) {
        Ok((_, salvaged)) => (Some(raw), salvaged, "CONTEXT_REPLY_READY", attempt),
        Err(_) => (None, false, "CONTEXT_INVALID_REPLY", attempt),
    }
}
