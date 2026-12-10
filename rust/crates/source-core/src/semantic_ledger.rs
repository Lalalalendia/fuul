//! Immutable per-session lexical decisions from source-bound chapter observations.
mod merge;
mod votes;

pub use merge::{merge_session, normalize_glossary, promote};
use crate::{
    book_text::{trim, Result},
    chapter_context as c,
    glossary_discovery::OrderedObject,
    translation_unicode::casefold,
};
use serde_json::{json, Map, Value};
use std::collections::{BTreeSet, HashSet};

pub fn build(
    snapshots: &[Value],
    glossary: &OrderedObject,
    paths: &[String],
    minimum: f64,
    now: f64,
) -> Result<Value> {
    if !minimum.is_finite() || !now.is_finite() {
        return Err("invalid semantic ledger policy".into());
    }
    let glossary = normalize_glossary(glossary);
    let authoritative: HashSet<_> = glossary
        .iter()
        .filter(|(_, row)| c::or_string(&row["authority"], "required") != "advisory")
        .map(|(key, _)| key.as_str())
        .collect();
    let allowed: BTreeSet<_> = paths.iter().filter(|p| !trim(p).is_empty()).map(|p| c::path(p)).collect();
    let mut collector = votes::Collector::default();
    let mut fingerprints = Vec::new();
    let mut covered = BTreeSet::new();
    for snapshot in snapshots.iter().filter(|v| v.is_object()) {
        let path = c::path(&c::field(snapshot, "chapter_path"));
        if !allowed.is_empty() && !allowed.contains(&path) {
            continue;
        }
        if !path.is_empty() {
            covered.insert(path.clone());
        }
        fingerprints.push(c::field(snapshot, "context_fingerprint"));
        collector.observe(snapshot, &path, &authoritative);
    }
    fingerprints.sort();
    let paths = if allowed.is_empty() { covered } else { allowed };
    let (bindings, conflicts, suspicious) = collector.reduce(minimum);
    let glossary_hash = c::glossary_fingerprint(&glossary);
    let body = json!({"schema_version":1,"chapter_paths":paths,
        "context_fingerprints":fingerprints,"project_glossary_fingerprint":glossary_hash,
        "bindings":bindings});
    Ok(json!({"schema_version":1,"created_at":now,"chapter_paths":paths,
        "project_glossary_fingerprint":glossary_hash,"ledger_fingerprint":c::sha(&body.to_string()),
        "bindings":bindings,"conflicts":conflicts,"suspicious_observations":suspicious}))
}

fn sorted_keys(map: &Map<String, Value>) -> Vec<&String> {
    let mut keys = map.keys().collect::<Vec<_>>();
    keys.sort_by(|a, b| (casefold(a), *a).cmp(&(casefold(b), *b)));
    keys
}
