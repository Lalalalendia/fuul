//! Original canonical/advisory reference formatting and update diagnostics.
use super::filter;
use serde_json::Value;
use std::collections::{HashMap, HashSet};

fn entries(rows: &[Value]) -> Vec<(String, Value)> {
    let mut positions = HashMap::new();
    let mut entries: Vec<(String, Value)> = Vec::new();
    for row in rows {
        let Some(key) = row["original"].as_str().filter(|s| !s.is_empty()) else {
            continue;
        };
        if let Some(&i) = positions.get(key) {
            entries[i] = (key.to_owned(), row.clone());
        } else {
            positions.insert(key.to_owned(), entries.len());
            entries.push((key.to_owned(), row.clone()));
        }
    }
    entries
}

fn value(row: &Value, key: &str, default: &str) -> Value {
    row.get(key)
        .cloned()
        .unwrap_or_else(|| Value::String(default.into()))
}

fn advisory(row: &Value) -> bool {
    row["authority"]
        .as_str()
        .is_some_and(|s| s.trim().eq_ignore_ascii_case("advisory"))
}

fn py_string(v: &Value) -> String {
    match v {
        Value::String(s) => s.clone(),
        Value::Null => "None".into(),
        Value::Bool(true) => "True".into(),
        Value::Bool(false) => "False".into(),
        _ => v.to_string(),
    }
}

fn cjk(c: char) -> bool {
    matches!(c, '\u{4e00}'..='\u{9fff}' | '\u{3040}'..='\u{30ff}' | '\u{ac00}'..='\u{d7af}')
}

fn warning(original: &str, rus: &Value) -> Option<String> {
    let original = original.trim().to_lowercase();
    let rus = py_string(rus).trim().to_lowercase();
    let mut warnings = Vec::new();
    if original == rus {
        if original.chars().any(cjk) {
            warnings.push("Term is untranslated (contains CJK characters).".to_owned());
        }
    } else {
        const NOISE: &str = " .,;:!?\"'()[]{}-–—_=/\\|<>`~@#$%^&*+0123456789\t\n\r";
        let chars: HashSet<char> = original.chars().filter(|c| !NOISE.contains(*c)).collect();
        if rus.chars().any(|c| chars.contains(&c)) {
            warnings.push("Artifacts/Untranslated chars detected.".to_owned());
        }
        // Python iterates a set here; sort symbols for reproducibility.
        let missing: Vec<String> = "()+/<>[]"
            .chars()
            .filter(|c| original.contains(*c) != rus.contains(*c))
            .map(|c| c.to_string())
            .collect();
        if !missing.is_empty() {
            warnings.push(format!(
                "Structural mismatch (check symbols: {}).",
                missing.join(" ")
            ));
        }
    }
    (!warnings.is_empty()).then(|| {
        format!(
            "{} Fix if error, ignore if intentional.",
            warnings.join(" ")
        )
    })
}

fn json_line(key: &str, row: &Value, update: bool) -> String {
    let rus = value(row, "rus", "");
    let mut note = value(row, "note", "");
    if advisory(row) {
        let text = note.as_str().unwrap_or("").trim();
        note = Value::String(format!("[CROSS-PROJECT ADVISORY: verify current-book meaning; do not treat as canonical] {text}").trim().to_owned());
    }
    let mut fields = vec![
        ("rus", rus.clone()),
        ("note", note),
        ("authority", value(row, "authority", "required")),
        ("scope", value(row, "scope", "project")),
    ];
    if update {
        if let Some(warning) = warning(key, &rus) {
            fields.push(("__WARNING__", Value::String(warning)));
        }
    }
    let body = fields
        .iter()
        .map(|(k, v)| format!("\"{k}\": {v}"))
        .collect::<Vec<_>>()
        .join(", ");
    format!("  {}: {{{body}}}", Value::String(key.to_owned()))
}

pub fn format_reference(rows: &[Value], text: &str, settings: &Value) -> (String, usize) {
    let entries = entries(rows);
    let keys: Vec<String> = entries.iter().map(|(key, _)| key.clone()).collect();
    let found = filter::select(&keys, text);
    let include_notes = settings["send_notes_in_sequence"].as_bool().unwrap_or(true);
    let update = settings["glossary_merge_mode"] == "update";
    let lines: Vec<String> = entries
        .iter()
        .filter(|(key, _)| found.contains(key))
        .filter_map(|(key, row)| {
            if include_notes {
                Some(json_line(key, row, update))
            } else if advisory(row) {
                None
            } else {
                row["rus"]
                    .as_str()
                    .filter(|s| !s.is_empty())
                    .map(|rus| format!("* \"{key}\": \"{rus}\""))
            }
        })
        .collect();
    let formatted = if include_notes && !lines.is_empty() {
        format!("{{\n{}\n}}", lines.join(",\n"))
    } else {
        lines.join("\n")
    };
    (formatted, found.len())
}
