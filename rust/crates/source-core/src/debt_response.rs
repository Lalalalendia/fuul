//! Independent repair response acceptance. Never accept unknown debt IDs or
//! transfer text from one durable source scope to another.
use crate::{
    book_text::Result,
    chapter_context::{field, list},
};
use serde_json::{json, Map, Value};
use std::collections::{HashMap, HashSet};

mod guards;
mod segment;
mod wire;

pub fn parse(raw: &str, pack: &Value) -> Result<Value> {
    let items = list(&pack["items"]);
    let mut expected = HashMap::new();
    for work in items {
        let id = field(work, "work_id");
        if id.is_empty() || work["kind"] != pack["kind"] || expected.insert(id, work).is_some() {
            return Err("invalid or duplicate debt pack identity".into());
        }
    }
    let mut accepted = Map::new();
    let mut errors = Map::new();
    let mut seen = HashSet::new();
    for item in wire::decode(raw) {
        let id = field(&item, "debt_id");
        let Some(work) = expected.get(&id) else {
            continue;
        };
        if !seen.insert(id.clone()) {
            continue;
        }
        let kind = field(pack, "kind");
        match segment::validate(&item, work, &kind) {
            Ok(result) => {
                accepted.insert(id, result);
            }
            Err(reason) => {
                let fingerprint = if kind == "alignment" {
                    guards::fingerprint(&item)
                } else {
                    String::new()
                };
                let error = if fingerprint.is_empty() {
                    reason
                } else {
                    format!("{reason} [candidate_fp:{fingerprint}]")
                };
                errors.insert(id, json!(error));
            }
        }
    }
    guards::reject_cross(items, &mut accepted, &mut errors);
    for id in expected.keys() {
        if !accepted.contains_key(id) && !errors.contains_key(id) {
            errors.insert(
                id.clone(),
                json!("DEBT_RESPONSE_MISSING: debt_id отсутствует в ответе"),
            );
        }
    }
    Ok(json!({"accepted":accepted,"errors":errors}))
}

#[cfg(test)]
mod tests;
