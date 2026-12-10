//! Source-bound semantic observations, never automatic glossary authority.
use crate::{
    book_text::trim,
    chapter_context::{first, list, or_string, string},
    translation_unicode::casefold,
};
use serde_json::{json, Value};
use std::collections::HashSet;

fn hangul(c: char) -> bool {
    matches!(c, '\u{ac00}'..='\u{d7af}')
}

fn target_residue(c: char) -> bool {
    hangul(c)
        || matches!(c, '\u{3400}'..='\u{4dbf}' | '\u{4e00}'..='\u{9fff}' |
        '\u{f900}'..='\u{faff}' | '\u{fffd}')
}

fn control(c: char) -> bool {
    matches!(c, '\u{0}'..='\u{8}' | '\u{b}' | '\u{c}' | '\u{e}'..='\u{1f}' | '\n' | '\r')
}

fn confidence(value: &Value) -> f64 {
    let number = match value {
        Value::Bool(v) => Some(if *v { 1.0 } else { 0.0 }),
        Value::String(s) => trim(s).parse::<f64>().ok(),
        _ => value.as_f64(),
    }
    .filter(|n| n.is_finite())
    .unwrap_or(0.75);
    (if number > 1.0 && number <= 100.0 {
        number / 100.0
    } else {
        number
    })
    .clamp(0.0, 1.0)
}

fn kind(value: &Value) -> String {
    let raw = first(value, &["kind", "type"], "other");
    let folded = casefold(trim(&raw));
    match folded.as_str() {
        "character" | "name" | "人物" => "person",
        "location" => "place",
        "org" | "organisation" => "organization",
        "skill" | "ability" | "move" => "technique",
        "person" | "alias" | "place" | "organization" | "event" | "technique" | "title"
        | "item" | "rank" | "concept" | "other" => &folded,
        _ => "other",
    }
    .to_owned()
}

fn candidates(raw: &Value) -> Vec<Value> {
    if let Some(rows) = raw.as_array() {
        return rows.clone();
    }
    if let Some(map) = raw.as_object() {
        for key in [
            "semantic_terms",
            "terms",
            "glossary_candidates",
            "candidates",
        ] {
            if let Some(rows) = raw[key].as_array() {
                return rows.clone();
            }
        }
        return map
            .iter()
            .filter_map(|(source, value)| {
                if let Some(fields) = value.as_object() {
                    let mut row = json!({"source":source});
                    row.as_object_mut().unwrap().extend(fields.clone());
                    Some(row)
                } else if !value.is_null() {
                    Some(json!({"source":source,"suggested_ru":string(value)}))
                } else {
                    None
                }
            })
            .collect();
    }
    Vec::new()
}

fn aliases(raw: &Value, source: &str, text: &str) -> Vec<String> {
    let values = if raw.is_string() {
        vec![raw.clone()]
    } else {
        list(raw).to_vec()
    };
    let mut result = Vec::new();
    for value in values {
        let value = or_string(&value, "");
        let alias = trim(&value);
        if !alias.is_empty()
            && alias != source
            && alias.chars().count() <= 120
            && (text.is_empty() || text.contains(alias))
            && !result.iter().any(|a| a == alias)
        {
            result.push(alias.to_owned());
        }
    }
    result
}

fn term(item: &Value, text: &str) -> Option<Value> {
    if !item.is_object() {
        return None;
    }
    let source = first(item, &["source", "original", "source_name", "term"], "");
    let source = trim(&source);
    let target = first(item, &["suggested_ru", "rus", "translation", "target"], "");
    let target = trim(&target);
    if source.is_empty()
        || target.is_empty()
        || source.chars().count() > 120
        || target.chars().count() > 180
        || target.chars().any(target_residue)
        || source.chars().any(control)
        || (!text.is_empty() && !text.contains(source))
    {
        return None;
    }
    let note = first(item, &["note", "role"], "");
    let note = trim(&note).chars().take(500).collect::<String>();
    Some(
        json!({"source":source,"suggested_ru":target,"kind":kind(item),
        "aliases":aliases(&item["aliases"],source,text),"note":note,
        "confidence":confidence(&item["confidence"]),
        "suspicious_source":source.chars().any(|c|hangul(c)||c=='\u{fffd}') }),
    )
}

pub fn normalize_terms(raw: &Value, source_text: &str) -> Vec<Value> {
    let mut seen = HashSet::new();
    candidates(raw)
        .iter()
        .filter_map(|row| term(row, source_text))
        .filter(|row| seen.insert((string(&row["source"]), string(&row["suggested_ru"]))))
        .collect()
}
