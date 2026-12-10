//! Session-only authority and explicit promotion policy, never implicit persistence.
use super::votes::confidence;
use crate::{
    book_text::trim, chapter_context as c, glossary_discovery::OrderedObject, glossary_enforcement,
    translation_unicode::casefold,
};
use serde_json::{json, Map, Value};
use std::collections::HashSet;

pub fn normalize_glossary(glossary: &OrderedObject) -> OrderedObject {
    let mut out: OrderedObject = Vec::new();
    for (key, value) in glossary {
        let key = trim(key);
        if key.is_empty() || value.is_null() {
            continue;
        }
        let row = if value.is_object() {
            let mut row = json!({"original":key});
            row.as_object_mut()
                .unwrap()
                .extend(value.as_object().unwrap().clone());
            row
        } else {
            json!({"original":key,"rus":c::string(value),"note":""})
        };
        put(&mut out, key.to_owned(), row);
    }
    out
}

fn put(out: &mut OrderedObject, key: String, row: Value) {
    if let Some((_, old)) = out.iter_mut().find(|(k, _)| *k == key) {
        *old = row;
    } else {
        out.push((key, row));
    }
}

pub fn merge_session(glossary: &OrderedObject, ledger: &Value) -> OrderedObject {
    let mut out = normalize_glossary(glossary);
    let Some(bindings) = ledger["bindings"].as_object() else {
        return out;
    };
    for original in sorted_keys(bindings) {
        let key = trim(original);
        if key.is_empty() {
            continue;
        }
        let value = &bindings[original];
        if !value.is_object() || trim(&c::first(value, &["rus", "translation"], "")).is_empty() {
            continue;
        }
        if out
            .iter()
            .any(|(k, v)| k == key && c::or_string(&v["authority"], "required") != "advisory")
        {
            continue;
        }
        let mut row = value.clone();
        row["original"] = json!(key);
        row["authority"] = json!("session_canonical");
        row["scope"] = json!("session");
        put(&mut out, key.to_owned(), row);
    }
    out
}

struct Candidate {
    key: String,
    value: Value,
    evidence: i64,
    confidence: f64,
    eligible: bool,
}

impl Candidate {
    fn new(key: &str, mut value: Value) -> Option<Self> {
        if key.is_empty()
            || !value.is_object()
            || trim(&c::first(&value, &["rus", "translation"], "")).is_empty()
        {
            return None;
        }
        value
            .as_object_mut()?
            .entry("original")
            .or_insert(json!(key));
        let provenance = &value["provenance"];
        let evidence = provenance["evidence_count"].as_i64().unwrap_or(0).max(0);
        let confidence = confidence(&provenance["confidence"]);
        let (eligible, enforcement) = glossary_enforcement::promotion(&value, evidence, confidence);
        value["enforcement"] = json!(enforcement);
        if value["provenance"].is_object() {
            value["provenance"]["enforcement_class"] = json!(enforcement);
        }
        Some(Self {
            key: key.to_owned(),
            value,
            evidence,
            confidence,
            eligible,
        })
    }

    fn row(self, ledger: &Value) -> Value {
        let mut provenance = self.value["provenance"]
            .as_object()
            .cloned()
            .unwrap_or_default();
        provenance.insert(
            "source".into(),
            json!("semantic_preflight_glossary_promotion"),
        );
        provenance.insert("promoted_from".into(), json!("session_canonical"));
        provenance.insert(
            "enforcement_class".into(),
            self.value["enforcement"].clone(),
        );
        provenance.insert(
            "ledger_fingerprint".into(),
            json!(c::field(ledger, "ledger_fingerprint")),
        );
        json!({"original":self.key,"rus":trim(&c::first(&self.value,&["rus","translation"],"")),
            "note":trim(&c::field(&self.value,"note")),"authority":"required","scope":"project",
            "enforcement":self.value["enforcement"],"provenance":provenance})
    }
}

pub fn promote(existing: &[Value], ledger: &Value, limit: usize) -> (Vec<Value>, Value) {
    let mut rows = existing
        .iter()
        .filter(|row| row.is_object() && !trim(&c::field(row, "original")).is_empty())
        .cloned()
        .collect::<Vec<_>>();
    let keys: HashSet<_> = rows
        .iter()
        .map(|row| trim(&c::field(row, "original")).to_owned())
        .collect();
    let (mut skipped_existing, mut skipped_invalid, mut withheld) = (0, 0, 0);
    let mut candidates = Vec::new();
    if let Some(bindings) = ledger["bindings"].as_object() {
        for (key, raw) in bindings {
            let key = trim(key);
            let Some(candidate) = Candidate::new(key, raw.clone()) else {
                skipped_invalid += 1;
                continue;
            };
            if keys.contains(key) {
                skipped_existing += 1;
            } else if candidate.eligible {
                candidates.push(candidate);
            } else {
                withheld += 1;
            }
        }
    }
    candidates.sort_by(|a, b| {
        b.evidence
            .cmp(&a.evidence)
            .then_with(|| b.confidence.total_cmp(&a.confidence))
            .then_with(|| (casefold(&a.key), &a.key).cmp(&(casefold(&b.key), &b.key)))
    });
    let available = candidates.len();
    let promoted = if limit == 0 {
        available
    } else {
        available.min(limit)
    };
    rows.extend(
        candidates
            .into_iter()
            .take(promoted)
            .map(|row| row.row(ledger)),
    );
    let stats = json!({"promoted":promoted,"skipped_existing":skipped_existing,
        "skipped_invalid":skipped_invalid,"withheld_session":withheld,"truncated":available-promoted,
        "total":rows.len()});
    (rows, stats)
}

fn sorted_keys(map: &Map<String, Value>) -> Vec<&String> {
    let mut keys = map.keys().collect::<Vec<_>>();
    keys.sort_by(|a, b| (casefold(a), *a).cmp(&(casefold(b), *b)));
    keys
}
