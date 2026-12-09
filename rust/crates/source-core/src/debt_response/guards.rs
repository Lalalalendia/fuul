//! Source-aware echo, repeated alignment candidate and cross-debt guards.
use crate::{
    chapter_context::{field, list, sha, string},
    translation_render::{contamination, sequence_ratio},
};
use regex::Regex;
use serde_json::{json, Map, Value};
use std::sync::OnceLock;

fn normalize(text: &str) -> String {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"[^0-9A-Za-zА-Яа-яЁё]+").unwrap())
        .replace_all(&text.to_lowercase().replace('ё', "е"), " ")
        .trim()
        .to_owned()
}

pub(super) fn covers(segment: &Value) -> Vec<String> {
    if let Some(cover) = segment["covers"].as_str() {
        vec![cover.to_owned()]
    } else {
        list(&segment["covers"]).iter().map(string).collect()
    }
}

pub(super) fn fingerprint(item: &Value) -> String {
    let mut canonical = Vec::new();
    for segment in list(&item["segments"]) {
        let ids = covers(segment);
        let Some(text) = segment["translation"].as_str() else {
            return String::new();
        };
        if ids.is_empty() || text.trim().is_empty() {
            return String::new();
        }
        canonical.push(json!({"covers":ids,"translation":normalize(text)}));
    }
    if canonical.is_empty() {
        String::new()
    } else {
        sha(&json!(canonical).to_string())[..24].to_owned()
    }
}

pub(super) fn meaningful(text: &str) -> bool {
    text.chars().any(|c| matches!(c, '0'..='9' | 'A'..='Z' | 'a'..='z' | 'А'..='Я' | 'а'..='я' | 'Ё' | 'ё' | '\u{3400}'..='\u{4dbf}' | '\u{4e00}'..='\u{9fff}' | '\u{f900}'..='\u{faff}' | '\u{3040}'..='\u{30ff}' | '\u{ac00}'..='\u{d7af}' | '\u{20000}'..='\u{2fa1f}'))
}

pub(super) fn echo(candidate: &str, target: &str, source: &str, repair_source: &str) -> bool {
    if contamination(candidate, target, repair_source, source, true) {
        return true;
    }
    let a = normalize(candidate);
    let b = normalize(target);
    let al = a.chars().count();
    let bl = b.chars().count();
    if al.min(bl) < 36 {
        return false;
    }
    let sa: String = repair_source
        .chars()
        .filter(|c| !c.is_whitespace())
        .collect();
    let sb: String = source.chars().filter(|c| !c.is_whitespace()).collect();
    if !sa.is_empty() && sa == sb {
        return false;
    }
    if a.contains(&b) && bl as f64 / al.max(1) as f64 >= 0.55 {
        return true;
    }
    let (short, long) = if al <= bl { (&a, &b) } else { (&b, &a) };
    al.min(bl) >= 48 && sequence_ratio(short, long) >= 0.93
}

fn atom_range(item: &Value) -> Option<(u64, u64)> {
    let ids = list(&item["payload"]["atom_ids"])
        .iter()
        .map(|v| string(v).parse::<u64>())
        .collect::<std::result::Result<Vec<_>, _>>()
        .ok()?;
    Some((*ids.iter().min()?, *ids.iter().max()?))
}

fn adjacent(left: &Value, right: &Value) -> bool {
    if left["chapter_id"] != right["chapter_id"] || left["job_id"] != right["job_id"] {
        return false;
    }
    let (Some((a, b)), Some((c, d))) = (atom_range(left), atom_range(right)) else {
        return false;
    };
    c.abs_diff(b).min(a.abs_diff(d)) <= 2
}

fn target(result: &Value) -> String {
    list(&result["segments"])
        .iter()
        .map(|s| field(s, "translation"))
        .collect::<Vec<_>>()
        .join("\n")
}

fn source(item: &Value) -> String {
    list(&item["payload"]["source_texts"])
        .iter()
        .map(string)
        .collect()
}

pub(super) fn reject_cross(
    items: &[Value],
    accepted: &mut Map<String, Value>,
    errors: &mut Map<String, Value>,
) {
    for (index, left) in items.iter().enumerate() {
        let left_id = field(left, "work_id");
        let Some(result) = accepted.get(&left_id) else {
            continue;
        };
        let left_target = target(result);
        let left_source = source(left);
        for right in &items[index + 1..] {
            let right_id = field(right, "work_id");
            let Some(result) = accepted.get(&right_id) else {
                continue;
            };
            if contamination(
                &left_target,
                &target(result),
                &left_source,
                &source(right),
                adjacent(left, right),
            ) {
                accepted.remove(&right_id);
                errors.insert(
                    right_id,
                    json!(format!(
                        "CROSS_ITEM_CONTAMINATION_SUSPECTED: target overlaps debt {left_id}"
                    )),
                );
            }
        }
    }
}
