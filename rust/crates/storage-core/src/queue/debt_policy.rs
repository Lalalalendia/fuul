//! Original bounded debt retry, context echo expansion and terminal rules.
use super::debt_scope;
use regex::Regex;
use serde_json::Value;
use std::sync::OnceLock;

pub(crate) fn non_countable(error: &str) -> bool {
    let upper = error.to_uppercase();
    [
        "GRACEFUL SHUTDOWN",
        "CANCELLED",
        "CANCELED",
        "RPD BUDGET EXHAUSTED",
        "BEFORE PROVIDER START",
        "NOT ATTEMPTED",
        "NON_COUNTABLE",
        "TEMPORARY LIMIT",
        "NETWORK ERROR",
        "HIGH DEMAND",
        "HTTP 503",
        " 503",
        "HTTP 429",
        " 429",
    ]
    .iter()
    .any(|marker| upper.contains(marker))
}

fn fingerprint_regex() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?i)\s*\[candidate_fp:([0-9a-f]{24})\]\s*$").unwrap())
}

fn fingerprint(error: &str) -> String {
    fingerprint_regex()
        .captures(error)
        .and_then(|caps| caps.get(1))
        .map(|m| m.as_str().to_lowercase())
        .unwrap_or_default()
}

fn reason(error: &str) -> String {
    fingerprint_regex().replace(error, "").trim().to_owned()
}

fn code(error: &str) -> String {
    let reason = reason(error);
    let head = reason.split(':').next().unwrap_or("").trim();
    let upper = head.to_uppercase();
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new("[^A-Z0-9]+").unwrap())
        .replace_all(&upper, "_")
        .trim_matches('_')
        .to_owned()
}

pub(crate) struct Retry {
    pub attempts: i64,
    pub status: &'static str,
    pub error: String,
    pub expansion: Option<Value>,
    pub flag: Option<&'static str>,
}

pub(crate) fn evaluate(kind: &str, payload: &Value, before: i64, old: &str, error: &str) -> Retry {
    let attempts = before.saturating_add(1);
    let alignment = payload["alignment_window_expanded"] == true;
    let missing = payload["missing_window_expanded"] == true;
    let expanded = alignment || missing || payload["editable_window_expanded"] == true;
    if matches!(kind, "alignment" | "missing")
        && code(error) == "CONTEXT_ECHO"
        && !expanded
        && attempts < 3
    {
        if let Some(expansion) = debt_scope::expand(payload, kind) {
            return Retry {
                attempts,
                status: "pending",
                error: error.to_owned(),
                expansion: Some(expansion),
                flag: Some(if kind == "alignment" {
                    "alignment_window_expanded"
                } else {
                    "missing_window_expanded"
                }),
            };
        }
    }
    terminal(kind, before, expanded, payload, old, error)
}

fn terminal(
    kind: &str,
    before: i64,
    expanded: bool,
    payload: &Value,
    old: &str,
    error: &str,
) -> Retry {
    let attempts = before.saturating_add(1);
    let current = fingerprint(error);
    let same = !current.is_empty() && current == fingerprint(old) && reason(error) == reason(old);
    let (flag, stored) = if kind == "alignment" && payload["alignment_window_expanded"] == true {
        (
            Some("expanded_alignment_failed"),
            format!("EXPANDED_ALIGNMENT_FAILED: {}", reason(error)),
        )
    } else if kind == "missing" && payload["missing_window_expanded"] == true {
        (
            Some("expanded_missing_failed"),
            format!("EXPANDED_MISSING_FAILED: {}", reason(error)),
        )
    } else if kind == "alignment" && !expanded && before >= 1 && same {
        (
            Some("stubborn_alignment_failed"),
            format!(
                "STUBBORN_ALIGNMENT_UNCHANGED_AFTER_RETRY: {} [candidate_fp:{current}]",
                reason(error)
            ),
        )
    } else {
        (None, error.to_owned())
    };
    let failed = flag.is_some()
        || error.starts_with("INTERNAL_SCOPE_MISMATCH")
        || error.starts_with("CROSS_ITEM_CONTAMINATION_SUSPECTED") && attempts >= 2
        || attempts >= 3;
    Retry {
        attempts,
        status: if failed { "failed" } else { "pending" },
        error: stored,
        expansion: None,
        flag,
    }
}
