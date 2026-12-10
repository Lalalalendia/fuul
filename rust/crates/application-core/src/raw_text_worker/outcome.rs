//! Keep accepted non-network paragraph truncation visible to callers.
use crate::types::Execution;
use fuul_source_core::raw_text;
use serde_json::{json, Value};

pub(super) struct Reply {
    pub html: Option<String>,
    pub partial: bool,
    pub status: &'static str,
    pub attempt: Value,
}

pub(super) fn reply(execution: &Execution) -> Reply {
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
        return Reply {
            html: None,
            partial,
            status: "PROVIDER_STOP",
            attempt,
        };
    }
    let key = if v["status"] == "ok" {
        "text"
    } else {
        "partial_text"
    };
    let raw = v[key].as_str().unwrap_or("");
    match raw_text::response(raw, partial, false) {
        Ok(html) => Reply {
            html: Some(html),
            partial,
            status: "RAW_TEXT_SETTLED",
            attempt,
        },
        Err(_) => Reply {
            html: None,
            partial,
            status: "RAW_TEXT_INVALID_REPLY",
            attempt,
        },
    }
}
