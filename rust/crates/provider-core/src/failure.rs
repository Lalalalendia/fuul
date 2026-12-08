//! Gemini HTTP error taxonomy, kept separate from transport failures and key state.
//! Raw response text stays with the caller; this record contains no credential.
use crate::ordered_json::Node;
use regex::Regex;
use serde_json::{json, Value};
use std::sync::OnceLock;

fn reasons(node: &Node, out: &mut Vec<String>) {
    match node {
        Node::Object(values) => {
            if let Some(reason) = node.get("reason") {
                let normalized = reason.string().trim().to_uppercase();
                if !normalized.is_empty() && !out.contains(&normalized) {
                    out.push(normalized);
                }
            }
            for (_, child) in values {
                reasons(child, out);
            }
        }
        Node::Array(values) => {
            for child in values {
                reasons(child, out);
            }
        }
        _ => {}
    }
}

fn nested_delay(node: &Node) -> Option<i64> {
    match node {
        Node::Object(values) => {
            for (key, value) in values {
                let key = key.to_lowercase();
                if key.contains("retry") && key.contains("delay") {
                    if let Some(n) = value
                        .number()
                        .or_else(|| value.get("seconds").and_then(Node::number))
                    {
                        return Some(n);
                    }
                }
                if let Some(n) = nested_delay(value) {
                    return Some(n);
                }
            }
            None
        }
        Node::Array(values) => values.iter().find_map(nested_delay),
        _ => None,
    }
}

fn retry_delay(details: &Node, message: &str) -> Option<i64> {
    let direct = details
        .get("details")
        .and_then(|v| v.at(0))
        .and_then(|v| v.get("metadata"))
        .and_then(|v| v.get("retryInfo"))
        .and_then(|v| v.get("retryDelay"))
        .and_then(|v| v.get("seconds"))
        .and_then(|v| v.string().parse::<i64>().ok());
    static RE: OnceLock<Regex> = OnceLock::new();
    direct.or_else(|| nested_delay(details)).or_else(|| {
        let re = RE.get_or_init(|| Regex::new(r"retry in ([\d.]+)s").unwrap());
        re.captures(message)?
            .get(1)?
            .as_str()
            .parse::<f64>()
            .ok()
            .map(|n| n as i64)
    })
}

fn has_any(text: &str, needles: &[&str]) -> bool {
    needles.iter().any(|needle| text.contains(needle))
}

fn bad_request(message: &str, reasons: &[String]) -> &'static str {
    if message.contains("user location") {
        return "GEOBLOCK";
    }
    if reasons.iter().any(|r| r == "API_KEY_INVALID")
        || has_any(
            message,
            &[
                "api key not valid",
                "api key is invalid",
                "invalid api key",
                "api key not found",
                "api key expired",
                "please pass a valid api key",
            ],
        )
    {
        return "AUTHENTICATION";
    }
    if (message.contains("model")
        && has_any(message, &["not found", "not supported", "unsupported"]))
        || reasons.first().is_some_and(|r| r == "MODEL_NOT_FOUND")
    {
        return "MODEL_NOT_FOUND";
    }
    "PROVIDER_REQUEST"
}

fn denied(status: u16, message: &str, provider_status: &str) -> &'static str {
    if message.contains("user location") {
        "GEOBLOCK"
    } else if message.contains("model")
        && has_any(message, &["not found", "not supported", "unavailable"])
    {
        "MODEL_NOT_FOUND"
    } else if status == 401
        || provider_status == "UNAUTHENTICATED"
        || has_any(
            message,
            &[
                "api key",
                "credential",
                "authentication",
                "unauthenticated",
                "access_token_type_unsupported",
                "access token type unsupported",
            ],
        )
    {
        "AUTHENTICATION"
    } else {
        "PROVIDER_REQUEST"
    }
}

pub fn classify(status: u16, raw: &str, model: &str) -> Value {
    let parsed = serde_json::from_str::<Node>(raw).unwrap_or_else(|_| {
        Node::Object(vec![(
            "error".into(),
            Node::Object(vec![(
                "message".into(),
                Node::Scalar(json!(format!(
                    "Status {status}: {}",
                    raw.chars().take(500).collect::<String>()
                ))),
            )]),
        )])
    });
    let root = parsed.at(0).unwrap_or(&parsed);
    let empty = Node::Object(Vec::new());
    let details = root.get("error").unwrap_or(&empty);
    let message = details
        .get("message")
        .map(Node::string)
        .unwrap_or_else(|| details.string());
    let lower = message.to_lowercase();
    let provider_status = details
        .get("status")
        .map(Node::string)
        .unwrap_or_default()
        .trim()
        .to_uppercase();
    let mut found = Vec::new();
    reasons(details, &mut found);
    let kind = match status {
        400 => bad_request(&lower, &found),
        401 | 403 => denied(status, &lower, &provider_status),
        404 if lower.contains("model") => "MODEL_NOT_FOUND",
        429 if lower.contains("perday") => "QUOTA_EXCEEDED",
        429 => "TEMPORARY_LIMIT",
        500.. => "PROVIDER_UNAVAILABLE",
        _ => "API_ERROR",
    };
    let mut result = json!({"kind":kind,"http_status":null,"provider_status":null,
        "provider_reason":null,"delay_seconds":null,"failure_stage":null,"model_id":null});
    if matches!(
        kind,
        "AUTHENTICATION" | "PROVIDER_REQUEST" | "PROVIDER_UNAVAILABLE"
    ) {
        result["http_status"] = json!(status);
        result["provider_status"] = json!((!provider_status.is_empty()).then_some(provider_status));
        result["provider_reason"] = json!(found.first());
    }
    if kind == "TEMPORARY_LIMIT" {
        result["delay_seconds"] = json!(retry_delay(details, &message)
            .map(|n| n.saturating_add(2))
            .unwrap_or(60));
    } else if kind == "PROVIDER_UNAVAILABLE" {
        result["delay_seconds"] = json!(if status == 503 { 20 } else { 25 });
        result["failure_stage"] = json!("RESPONSE_HEADERS");
        result["model_id"] = json!((!model.trim().is_empty()).then_some(model.trim()));
    }
    result
}

pub(crate) fn first_stream_reason(raw: &str) -> Option<String> {
    let node: Node = serde_json::from_str(raw).ok()?;
    let mut found = Vec::new();
    reasons(node.get("error")?, &mut found);
    found.into_iter().next()
}
