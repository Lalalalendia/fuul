//! Targeted debt replacement; never partially overwrite an accepted segment.
use crate::{
    book_text::{trim, Result},
    chapter_context::{field, list},
    coverage_model::{covered, id, position, segment, source_scope, sources, strings, Coverage},
    translation_salvage::{leaks, salvage},
};
use serde_json::{json, Value};
use std::collections::{BTreeSet, HashMap};

pub fn mark(c: &Coverage, ids: &[String], reason: &str) -> Coverage {
    let mut out = c.clone();
    let ids = ids.iter().cloned().collect::<BTreeSet<_>>();
    out.segments
        .retain(|s| !covered(s).iter().any(|a| ids.contains(a)));
    out.update_missing();
    out.invalid.push(json!({"reason":reason,"atom_ids":ids}));
    out
}
pub fn missing_debts(c: &Coverage) -> Result<Vec<Value>> {
    let atoms = c
        .atoms
        .iter()
        .map(|a| (id(a), a))
        .collect::<HashMap<_, _>>();
    c.missing.iter().map(|a|{
        let atom=atoms.get(a).ok_or("missing atom outside scope")?;
        Ok(json!({"debt_kind":"missing","job_id":field(atom,"job_id"),"atom_ids":[a],"source_texts":[field(atom,"source_text")],"current_translation":"","reason":"uncovered_source_atom"}))
    }).collect()
}
pub fn apply_repairs(c: &Coverage, results: &[Value]) -> Coverage {
    let mut out = c.clone();
    let sources = sources(&c.atoms);
    for result in results {
        let mut segments = Vec::new();
        let mut ids = BTreeSet::new();
        let mut valid = true;
        for s in list(&result["segments"]) {
            let covers = covered(s);
            if covers.is_empty()
                || covers
                    .iter()
                    .any(|a| !sources.contains_key(a) || !ids.insert(a.clone()))
            {
                valid = false;
                break;
            }
            let source = source_scope(&covers, &sources);
            let cleaned = salvage(&field(s, "translation"), &source);
            if !cleaned.safe
                || trim(&cleaned.text).is_empty()
                || !leaks(&cleaned.text, &source).is_empty()
            {
                valid = false;
                break;
            }
            segments.push(segment(
                &c.job,
                &field(s, "segment_id"),
                &covers,
                &cleaned.text,
                "debt_repair",
            ));
        }
        if !valid || segments.is_empty() {
            out.invalid
                .push(json!({"reason":"invalid_debt_repair_result"}));
            continue;
        }
        let declared = strings(&result["atom_ids"])
            .into_iter()
            .filter(|a| !a.is_empty())
            .collect::<BTreeSet<_>>();
        let replacement = if declared.is_empty() { &ids } else { &declared };
        if replacement.is_empty() || replacement != &ids {
            out.invalid.push(json!({"reason":"debt_repair_scope_mismatch","declared_atoms":declared,"candidate_atoms":ids}));
            continue;
        }
        let crossing = out
            .segments
            .iter()
            .map(covered)
            .filter(|a| {
                a.iter().any(|i| replacement.contains(i))
                    && !a.iter().all(|i| replacement.contains(i))
            })
            .collect::<Vec<_>>();
        if !crossing.is_empty() {
            out.invalid.push(json!({"reason":"debt_repair_partial_overlap","replacement_atoms":replacement,"crossing_segments":crossing}));
            continue;
        }
        out.segments
            .retain(|s| !covered(s).iter().any(|a| replacement.contains(a)));
        out.segments.extend(segments);
    }
    let indices = c
        .atoms
        .iter()
        .map(|a| (id(a), position(a)))
        .collect::<HashMap<_, _>>();
    out.segments.sort_by_key(|s| {
        covered(s)
            .iter()
            .map(|a| indices.get(a).copied().unwrap_or(1_000_000_000))
            .min()
            .unwrap_or(i64::MAX)
    });
    out.update_missing();
    out
}

/// Recheck the saved repair scope against the actual rebuilt source. A
/// corrupt or crossing repair may not silently disappear in local resume.
pub fn apply_checked_repairs(c: &Coverage, results: &[Value]) -> Result<Coverage> {
    let source = sources(&c.atoms);
    let mut out = c.clone();
    for result in results {
        let payload = &result["payload"];
        let ids = strings(&payload["atom_ids"]);
        let texts = list(&payload["source_texts"]);
        let declared = strings(&result["atom_ids"]);
        if result["job_id"] != c.job
            || ids.is_empty()
            || ids != declared
            || ids.len() != texts.len()
            || ids.iter().collect::<BTreeSet<_>>().len() != ids.len()
            || ids
                .iter()
                .zip(texts)
                .any(|(id, text)| source.get(id).map(String::as_str) != text.as_str())
        {
            return Err("INTERNAL_SCOPE_MISMATCH: durable repair source atoms".into());
        }
        let before = out.invalid.len();
        let candidate = apply_repairs(&out, std::slice::from_ref(result));
        if candidate.invalid.len() != before {
            return Err("INTERNAL_SCOPE_MISMATCH: durable repair coverage".into());
        }
        out = candidate;
    }
    Ok(out)
}
