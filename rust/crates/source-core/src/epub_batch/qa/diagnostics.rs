//! Shared Python-shaped QA findings and evidence identifiers.
use serde_json::{json, Value};

pub(super) fn finding(
    code: &str,
    severity: &str,
    blocking: bool,
    message: String,
    evidence: Value,
) -> Value {
    json!({"code":code,"severity":severity,"blocking":blocking,"message":message,"evidence":evidence})
}

// Python repr for ordinary lexical strings, including quote selection.
pub(super) fn quote(text: &str) -> String {
    let delimiter = if text.contains('\'') && !text.contains('"') {
        '"'
    } else {
        '\''
    };
    let mut out = String::new();
    out.push(delimiter);
    for c in text.chars() {
        match c {
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if c == delimiter => {
                out.push('\\');
                out.push(c);
            }
            _ => out.push(c),
        }
    }
    out.push(delimiter);
    out
}

pub(super) fn slot_ids(slots: &[usize]) -> Vec<String> {
    slots
        .iter()
        .map(|index| format!("TGT_{index:06}"))
        .collect()
}
