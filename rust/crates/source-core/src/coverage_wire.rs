//! Provider JSON/JSONL transport parsing; preserves malformed-line accounting.
use crate::book_text::{py_space, trim};
use regex::Regex;
use serde_json::Value;
use std::sync::OnceLock;

pub(crate) fn json_items(raw: &str) -> (Vec<Value>, Vec<usize>) {
    let mut text = trim(raw).to_owned();
    if text.starts_with("\x60\x60\x60") {
        static FENCE: OnceLock<Regex> = OnceLock::new();
        text = trim(
            &FENCE
                .get_or_init(|| {
                    Regex::new(r"(?i)^\s*\x60\x60\x60(?:json|jsonl)?\s*|\s*\x60\x60\x60\s*$")
                        .unwrap()
                })
                .replace_all(&text, ""),
        )
        .to_owned();
    }
    if let Ok(v) = serde_json::from_str::<Value>(&text) {
        if let Some(a) = v["segments"]
            .as_array()
            .or_else(|| v["translations"].as_array())
            .or_else(|| v.as_array())
        {
            return (a.clone(), vec![]);
        }
        if v.is_object() && (v.get("covers").is_some() || v.get("unit_id").is_some()) {
            return (vec![v], vec![]);
        }
    }
    let mut items = Vec::new();
    let mut malformed = Vec::new();
    for (i, line) in text.lines().enumerate() {
        let line = trim(line);
        if line.is_empty() || line.starts_with("\x60\x60\x60") {
            continue;
        }
        if let Some(item) = parse_line(line) {
            items.push(item);
        } else if let Some(adjacent) = parse_adjacent(line) {
            items.extend(adjacent);
        } else {
            malformed.push(i + 1);
        }
    }
    (items, malformed)
}

fn parse_line(line: &str) -> Option<Value> {
    let raw = line.trim_end_matches(',');
    if !matches!(raw, "" | "[" | "]" | "{" | "}") {
        let mut stream = serde_json::Deserializer::from_str(raw).into_iter::<Value>();
        if let Some(Ok(v)) = stream.next() {
            let rest = trim(&raw[stream.byte_offset()..]);
            if !v.is_null()
                && rest
                    .chars()
                    .all(|c| py_space(c) || matches!(c, ',' | ']' | '}' | '"' | '\''))
            {
                return Some(v);
            }
        }
    }
    None
}

fn parse_adjacent(line: &str) -> Option<Vec<Value>> {
    let mut rest = line;
    let mut adjacent = Vec::new();
    let mut valid = true;
    loop {
        rest = rest.trim_start_matches(|c| py_space(c) || c == ',');
        if rest.is_empty() {
            break;
        }
        let mut stream = serde_json::Deserializer::from_str(rest).into_iter::<Value>();
        match stream.next() {
            Some(Ok(v)) if v.is_object() => {
                adjacent.push(v);
                rest = &rest[stream.byte_offset()..];
            }
            _ => {
                valid = false;
                break;
            }
        }
    }
    (valid && adjacent.len() > 1).then_some(adjacent)
}
