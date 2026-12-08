//! Frozen chapter memory, fingerprints, source-bound conflict detection and
//! bounded predecessor continuity. No model calls or persistence.
use crate::{
    book_text::{trim, Result},
    glossary_discovery::OrderedObject,
    translation_unicode::casefold,
};
use regex::Regex;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    collections::{HashMap, HashSet},
    sync::OnceLock,
};
pub const SCHEMA_VERSION: i64 = 3;
pub const PROMPT_VERSION: i64 = 5;
pub const TAIL_CHARS: i64 = 2400;
pub const MODEL_FIELDS: &[&str] = &[
    "summary",
    "pov",
    "tone_and_register",
    "setting",
    "active_entities",
    "relationships",
    "important_events",
    "continuity_in",
    "continuity_out",
    "ambiguous_references",
    "reveal_constraints",
];
fn list_field(k: &str) -> bool {
    !matches!(k, "summary" | "pov" | "tone_and_register")
}
pub(crate) fn list(v: &Value) -> &[Value] {
    v.as_array().map(Vec::as_slice).unwrap_or(&[])
}
pub(crate) fn string(v: &Value) -> String {
    match v {
        Value::Null => String::new(),
        Value::String(s) => s.clone(),
        Value::Bool(b) => {
            if *b {
                "True".into()
            } else {
                "False".into()
            }
        }
        _ => v.to_string(),
    }
}
pub(crate) fn truthy(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64() != Some(0.0),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}
pub(crate) fn or_string(v: &Value, default: &str) -> String {
    if truthy(v) {
        string(v)
    } else {
        default.to_owned()
    }
}
pub(crate) fn field(v: &Value, k: &str) -> String {
    or_string(&v[k], "")
}
pub(crate) fn first(v: &Value, keys: &[&str], default: &str) -> String {
    keys.iter()
        .find(|k| truthy(&v[**k]))
        .map(|k| string(&v[*k]))
        .unwrap_or_else(|| default.into())
}
pub(crate) fn path(s: &str) -> String {
    s.replace('\\', "/")
}
pub fn sha(s: &str) -> String {
    format!("{:x}", Sha256::digest(s.as_bytes()))
}
fn fingerprint(v: &Value) -> String {
    sha(&v.to_string())
}
pub fn glossary_fingerprint(rows: &OrderedObject) -> String {
    let mut result = Vec::new();
    for (original, v) in rows {
        if v.is_null() {
            continue;
        }
        let (rus, note, authority, scope) = if v.is_object() {
            (
                first(v, &["rus", "translation"], ""),
                field(v, "note"),
                or_string(&v["authority"], "required"),
                or_string(&v["scope"], "project"),
            )
        } else {
            (
                string(v),
                String::new(),
                "required".into(),
                "project".into(),
            )
        };
        result.push((casefold(original),original.clone(),json!({"original":original,"rus":trim(&rus),"note":trim(&note),"authority":authority,"scope":scope})));
    }
    result.sort_by(|a, b| (&a.0, &a.1).cmp(&(&b.0, &b.1)));
    fingerprint(&json!(result.into_iter().map(|x| x.2).collect::<Vec<_>>()))
}
/// The Python list contract fingerprints every nonempty row, including duplicates.
pub fn glossary_list_fingerprint(rows: &[Value]) -> String {
    let mut result = Vec::new();
    for v in rows.iter().filter(|x| x.is_object()) {
        let raw = field(v, "original");
        let original = trim(&raw);
        if original.is_empty() {
            continue;
        }
        result.push((casefold(original),original.to_owned(),json!({"original":original,"rus":trim(&first(v,&["rus","translation"],"")),"note":trim(&field(v,"note")),"authority":or_string(&v["authority"],"required"),"scope":or_string(&v["scope"],"project")})));
    }
    result.sort_by(|a, b| (&a.0, &a.1).cmp(&(&b.0, &b.1)));
    fingerprint(&json!(result.into_iter().map(|x| x.2).collect::<Vec<_>>()))
}
pub fn batches(
    chapters: &[String],
    sizes: &Value,
    limit: i64,
    ordered: &[String],
) -> Vec<Vec<String>> {
    let cap = if limit == 0 { 30000 } else { limit.max(2500) } as i128;
    let positions = ordered
        .iter()
        .enumerate()
        .filter(|(_, p)| !trim(p).is_empty())
        .map(|(i, p)| (path(p), i))
        .collect::<HashMap<_, _>>();
    let mut result = Vec::new();
    let mut current = Vec::new();
    let mut total = 0i128;
    let mut previous = None;
    for raw in chapters {
        let p = path(raw);
        if p.is_empty() {
            continue;
        }
        let pos = positions.get(&p).copied();
        let gap = !positions.is_empty()
            && (pos.is_none() || previous.is_none() || previous.map(|i: usize| i + 1) != pos);
        let size = sizes
            .get(raw)
            .or_else(|| sizes.get(&p))
            .and_then(Value::as_i64)
            .unwrap_or(0)
            .max(1) as i128;
        if !current.is_empty() && (gap || total + size > cap) {
            result.push(std::mem::take(&mut current));
            total = 0;
        }
        if size > cap {
            result.push(vec![p]);
            previous = pos;
            continue;
        }
        current.push(p);
        total += size;
        previous = pos;
    }
    if !current.is_empty() {
        result.push(current);
    }
    result
}
pub fn bounded_tail(text: &str, limit: i64) -> String {
    let s = trim(text);
    let cap = if limit == 0 {
        TAIL_CHARS
    } else {
        limit.max(200)
    } as usize;
    let count = s.chars().count();
    if count <= cap {
        return s.to_owned();
    }
    let start = s.char_indices().nth(count - cap).unwrap().0;
    let tail = &s[start..];
    for marker in ["\n\n", "\n", ". ", "! ", "? ", "… "] {
        if let Some(pos) = tail.find(marker) {
            if tail[..pos].chars().count() <= cap / 3 {
                return tail[pos + marker.len()..]
                    .trim_start_matches(crate::book_text::py_space)
                    .to_owned();
            }
        }
    }
    tail.to_owned()
}
pub fn predecessor(raw: &Value) -> Value {
    json!({"chapter_path":path(&field(raw,"chapter_path")),"source_hash":field(raw,"source_hash"),"translation_tail_hash":field(raw,"translation_tail_hash"),"translation_tail":trim(&field(raw,"translation_tail"))})
}
pub fn normalize_model(raw: &Value) -> Result<Value> {
    if !raw.is_object() {
        return Err("chapter context entry must be an object".into());
    }
    let mut out = json!({});
    for &k in MODEL_FIELDS {
        let v = &raw[k];
        out[k] = if list_field(k) {
            if v.is_null() || v.as_str() == Some("") {
                json!([])
            } else if v.is_array() {
                v.clone()
            } else {
                json!([v])
            }
        } else {
            json!(trim(&string(v)))
        };
    }
    Ok(out)
}
fn fingerprint_payload(snapshot: &Value, normalized: &Value) -> Value {
    json!({"chapter_path":path(&field(snapshot,"chapter_path")),"source_hash":field(snapshot,"source_hash"),"glossary_fingerprint":field(snapshot,"glossary_fingerprint"),"schema_version":snapshot["schema_version"].as_i64().unwrap_or(0),"prompt_version":snapshot["prompt_version"].as_i64().unwrap_or(0),"predecessor":predecessor(&snapshot["predecessor"]),"context":normalized,"semantic_terms":list(&snapshot["semantic_terms"])})
}
pub fn policy_current(snapshot: &Value, glossary_hash: &str) -> bool {
    let Ok(normalized) = normalize_model(snapshot) else {
        return false;
    };
    if snapshot["schema_version"].as_i64() != Some(SCHEMA_VERSION)
        || snapshot["prompt_version"].as_i64() != Some(PROMPT_VERSION)
        || field(snapshot, "glossary_fingerprint") != glossary_hash
    {
        return false;
    }
    let stored = field(snapshot, "context_fingerprint");
    !stored.is_empty() && stored == fingerprint(&fingerprint_payload(snapshot, &normalized))
}
pub fn current(snapshot: &Value, source_hash: &str, glossary_hash: &str, upstream: &Value) -> bool {
    policy_current(snapshot, glossary_hash)
        && field(snapshot, "source_hash") == source_hash
        && predecessor(&snapshot["predecessor"]) == predecessor(upstream)
}
pub fn make_snapshot(
    chapter: &str,
    source_hash: &str,
    glossary_hash: &str,
    context: &Value,
    upstream: &Value,
    semantic: &[Value],
    generated_at: f64,
) -> Result<Value> {
    let normalized = normalize_model(context)?;
    let mut out = json!({"chapter_path":path(chapter),"source_hash":source_hash,"glossary_fingerprint":glossary_hash,"schema_version":SCHEMA_VERSION,"prompt_version":PROMPT_VERSION,"generated_at":generated_at,"predecessor":predecessor(upstream),"semantic_terms":semantic.iter().filter(|x|x.is_object()).cloned().collect::<Vec<_>>()});
    out["context_fingerprint"] = json!(fingerprint(&fingerprint_payload(&out, &normalized)));
    out.as_object_mut()
        .unwrap()
        .extend(normalized.as_object().unwrap().clone());
    Ok(out)
}
pub fn model_facing(snapshot: &Value) -> Option<Value> {
    if !snapshot.is_object() {
        return None;
    }
    let mut out = json!({"chapter_path":field(snapshot,"chapter_path")});
    for &k in MODEL_FIELDS {
        out[k] = if list_field(k) {
            json!(list(&snapshot[k]))
        } else {
            json!(field(snapshot, k))
        };
    }
    out["context_fingerprint"] = json!(field(snapshot, "context_fingerprint"));
    let p = predecessor(&snapshot["predecessor"]);
    if truthy(&p["chapter_path"]) {
        let mut v = json!({"chapter_path":p["chapter_path"]});
        if truthy(&p["translation_tail"]) {
            v["translation_tail"] = p["translation_tail"].clone();
        }
        out["predecessor"] = v;
    }
    Some(out)
}
fn gender(value: &str) -> Option<&'static str> {
    static RE: OnceLock<(Regex, Regex)> = OnceLock::new();
    let (f,m)=RE.get_or_init(||(
        Regex::new(r"(?i)(?:\bженщин(?:а|ы|е|у|ой)?\b|\bженск(?:ий|ая|ое|ие)\b|\bженский\s+пол\b|\bfemale\b|\bсамк(?:а|и|е|у|ой)?\b|她)").unwrap(),
        Regex::new(r"(?i)(?:\bмужчин(?:а|ы|е|у|ой)?\b|\bмужск(?:ой|ая|ое|ие)\b|\bмужской\s+пол\b|\bmale\b|\bсам(?:ец|ца|цу|цом|це)\b|他)").unwrap()));
    match (f.is_match(value), m.is_match(value)) {
        (true, false) => Some("female"),
        (false, true) => Some("male"),
        _ => None,
    }
}
pub fn conflicts(context: &Value, glossary: &OrderedObject, chapter: &str) -> Vec<Value> {
    static ENTITY: OnceLock<Regex> = OnceLock::new();
    let entity_re = ENTITY.get_or_init(|| {
        Regex::new(r"(?i)(?:персонаж|псевдоним|имя(?:\b|;)|божество|животное)").unwrap()
    });
    let Ok(normalized) = normalize_model(context) else {
        return Vec::new();
    };
    let by_key = glossary
        .iter()
        .map(|(k, v)| (trim(k), v))
        .collect::<HashMap<_, _>>();
    let mut conflicts = Vec::new();
    for entity in list(&normalized["active_entities"])
        .iter()
        .filter(|v| v.is_object())
    {
        let raw = field(entity, "source_name");
        let source = trim(&raw);
        let raw = field(entity, "gender_or_grammar");
        let context = trim(&raw);
        let Some(c_gender) = gender(context) else {
            continue;
        };
        if source.is_empty() {
            continue;
        }
        let mut names = vec![source.to_owned()];
        let aliases = &entity["aliases"];
        if let Some(a) = aliases.as_array() {
            names.extend(a.iter().map(|v| trim(&or_string(v, "")).to_owned()));
        } else if truthy(aliases) {
            names.push(trim(&string(aliases)).to_owned());
        }
        let mut evidence = Vec::new();
        let mut seen = HashSet::new();
        for term in names {
            if term.is_empty() || !seen.insert(term.clone()) {
                continue;
            }
            let Some(entry) = by_key.get(term.as_str()).filter(|v| v.is_object()) else {
                continue;
            };
            let raw = field(entry, "note");
            let note = trim(&raw);
            if !entity_re.is_match(note) {
                continue;
            }
            let Some(gender) = gender(note) else {
                continue;
            };
            if gender == c_gender {
                continue;
            }
            evidence.push(json!({"source_term":term,"target":trim(&first(entry,&["rus","translation"],"")),"glossary_value":gender,"glossary_note":note,"authority":or_string(&entry["authority"],"required"),"scope":or_string(&entry["scope"],"project")}));
        }
        if evidence.is_empty() {
            continue;
        }
        let severity = if evidence.iter().any(|e| e["authority"] != "advisory") {
            "high"
        } else {
            "medium"
        };
        conflicts.push(json!({"type":"gender_mismatch","field":"gender_or_grammar","severity":severity,"status":"needs_resolution","chapter_path":path(chapter),"entity_source_name":source,"context_value":c_gender,"context_text":context,"glossary_evidence":evidence}));
    }
    conflicts
}
pub fn conflict_fingerprint(conflicts: &Value) -> String {
    fingerprint(&json!(list(conflicts)))
}
