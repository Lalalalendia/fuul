//! Stable public QC API and incremental merge/fingerprint orchestration.
use crate::{
    book_text::{trim, Result},
    chapter_context::{field, list, sha},
    quality_common::{n, severity},
    translation_unicode::casefold,
};
use serde_json::{json, Value};
use std::collections::HashSet;

pub mod literary;
pub mod repair;
pub mod semantic;

pub use crate::quality_chapter::chapter;
pub use crate::quality_project::{numbering_fast, project, structure};

fn merge_maps(a: &Value, b: &Value) -> Value {
    let mut m = a.as_object().cloned().unwrap_or_default();
    m.extend(b.as_object().cloned().unwrap_or_default());
    Value::Object(m)
}
fn uniq_flags(flags: impl Iterator<Item = Value>) -> Vec<Value> {
    let mut seen = HashSet::new();
    flags
        .filter(|v| {
            !trim(&crate::chapter_context::string(v)).is_empty() && seen.insert(v.to_string())
        })
        .collect()
}
pub fn merge_structure(old: &Value, patch: &Value) -> Value {
    let structural = |v: &Value| {
        matches!(
            v.as_str(),
            Some("duplicate_num" | "gap" | "jump_back" | "duplicate_title")
        )
    };
    let issues = list(&old["issues"])
        .iter()
        .filter(|v| v.is_object() && !structural(&v["key"]))
        .chain(list(&patch["issues"]).iter().filter(|v| v.is_object()))
        .cloned()
        .collect::<Vec<_>>();
    let flags = uniq_flags(
        list(&old["flags"])
            .iter()
            .filter(|v| !structural(v))
            .chain(list(&patch["flags"]))
            .cloned(),
    );
    let mut out = if old.is_object() {
        old.clone()
    } else {
        json!({})
    };
    out["severity"] = json!(severity(&flags, &issues));
    out["flags"] = json!(flags);
    out["issues"] = json!(issues);
    out["metrics"] = merge_maps(&old["metrics"], &patch["metrics"]);
    out
}
pub fn merge(local: &Value, patch: &Value) -> Value {
    let mut seen = HashSet::new();
    let issues = list(&local["issues"])
        .iter()
        .chain(list(&patch["issues"]))
        .filter(|i| i.is_object() && seen.insert(json!([i["key"], i["hit"], i["pos"]]).to_string()))
        .cloned()
        .collect::<Vec<_>>();
    let flags = uniq_flags(
        list(&local["flags"])
            .iter()
            .chain(list(&patch["flags"]))
            .cloned(),
    );
    json!({"severity":severity(&flags,&issues),"flags":flags,"issues":issues,"metrics":merge_maps(&local["metrics"],&patch["metrics"]),"len":n(local,"len"),"body_sig":field(local,"body_sig"),"title_sig":field(local,"title_sig")})
}
pub fn run_project(chapters: &[Value], stale: Option<&[Value]>, cached: &Value) -> Result<Value> {
    let mut locals = json!({});
    let stale = stale.map(|s| s.iter().filter_map(Value::as_i64).collect::<HashSet<_>>());
    for c in chapters {
        let id = n(c, "id");
        if id <= 0 {
            continue;
        }
        let k = id.to_string();
        let old = &cached[&k];
        locals[&k] = if stale.as_ref().is_some_and(|s| !s.contains(&id)) && old.is_object() {
            old.clone()
        } else {
            chapter(c)?
        };
    }
    let patches = project(chapters, &locals);
    let mut out = json!({});
    for c in chapters {
        let id = n(c, "id");
        if id > 0 {
            let k = id.to_string();
            out[&k] = merge(&locals[&k], &patches[&k]);
        }
    }
    Ok(out)
}
pub fn glossary_revision(glossary: &[Value]) -> String {
    let mut rows = glossary
        .iter()
        .filter(|v| v.is_object())
        .map(
            |v| json!({"original":field(v,"original"),"rus":field(v,"rus"),"note":field(v,"note")}),
        )
        .collect::<Vec<_>>();
    rows.sort_by_cached_key(|v| {
        [
            casefold(&field(v, "original")),
            casefold(&field(v, "rus")),
            casefold(&field(v, "note")),
        ]
    });
    sha(&json!(rows).to_string())
}
pub fn fingerprint(text: &str, glossary_hash: &str, version: i64) -> Value {
    json!({"translation_hash":sha(text),"glossary_revision":glossary_hash,"qc_version":version})
}
pub fn current(qc: &Value, fingerprint: &Value) -> bool {
    let saved = &qc["_fingerprint"];
    saved.is_object()
        && fingerprint
            .as_object()
            .is_some_and(|m| m.iter().all(|(k, v)| saved.get(k) == Some(v)))
}
pub fn attach(qc: &Value, fp: &Value) -> Value {
    let mut out = if qc.is_object() {
        qc.clone()
    } else {
        json!({})
    };
    out["_fingerprint"] = fp.clone();
    out
}
