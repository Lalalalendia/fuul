//! Reconcile each provider claim against the immutable source atom scope.
use crate::{
    book_text::{trim, Result},
    chapter_context::field,
    coverage_model::{
        contract, covered, index, issue, segment, source_scope, sources, strings, validate_atoms,
        Coverage,
    },
    coverage_wire::json_items,
    translation_atoms::meaningful_target,
    translation_salvage::{leaks, salvage},
};
use regex::Regex;
use serde_json::{json, Value};
use std::{
    collections::{HashMap, HashSet},
    sync::OnceLock,
};

fn normalize_covers(v: &Value, indices: &HashMap<String, usize>) -> Option<Vec<String>> {
    let values = if let Some(s) = v.as_str() {
        vec![s.to_owned()]
    } else if v.is_array() {
        strings(v)
    } else {
        return None;
    };
    let mut out = Vec::new();
    for value in values {
        let atom = trim(&value);
        if indices.contains_key(atom) || !atom.contains(',') {
            out.push(atom.into());
            continue;
        }
        let parts = atom.split(',').map(trim).collect::<Vec<_>>();
        if parts
            .iter()
            .all(|p| !p.is_empty() && indices.contains_key(*p))
        {
            out.extend(parts.into_iter().map(str::to_owned));
        } else {
            out.push(atom.into());
        }
    }
    Some(out)
}
fn cjk(text: &str) -> bool {
    text.chars().any(|c|matches!(c,'\u{3400}'..='\u{4dbf}'|'\u{4e00}'..='\u{9fff}'|'\u{f900}'..='\u{faff}'|'\u{3040}'..='\u{30ff}'|'\u{ac00}'..='\u{d7af}'|'\u{20000}'..='\u{2fa1f}'))
}
fn marker(text: &str) -> bool {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?i)\b(?:TSEG|TSRC)_").unwrap())
        .is_match(text)
}
fn reconcile_items(
    items: Vec<Value>,
    malformed: Vec<usize>,
    atoms: &[Value],
    job: &str,
    enforce: bool,
) -> Result<Coverage> {
    validate_atoms(atoms, job)?;
    let mut result = Coverage::new(job, atoms);
    if atoms.is_empty() {
        return Ok(result);
    }
    let indices = index(atoms);
    let sources = sources(atoms);
    let rows = if enforce { contract(atoms) } else { Vec::new() };
    if !malformed.is_empty() {
        result
            .invalid
            .push(json!({"reason":"malformed_lines","lines":malformed}));
    }
    let mut used = HashSet::new();
    for item in items {
        let Some((ids, text)) = decode_item(&item, &indices, &sources, &mut result) else {
            continue;
        };
        if !validate_claim(&ids, &indices, &rows, enforce, &mut result) {
            continue;
        }
        if !accept_overlap(&ids, &indices, &used, &mut result) {
            continue;
        }
        let sid = format!("s{:06}", result.segments.len());
        used.extend(ids.iter().cloned());
        result
            .segments
            .push(segment(job, &sid, &ids, trim(&text), "translation"));
    }
    result.segments.sort_by_key(|s| {
        covered(s)
            .iter()
            .map(|id| indices[id])
            .min()
            .unwrap_or(usize::MAX)
    });
    result.update_missing();
    Ok(result)
}
pub fn reconcile(raw: &str, atoms: &[Value], job: &str, enforce: bool) -> Result<Coverage> {
    let (items, malformed) = json_items(raw);
    reconcile_items(items, malformed, atoms, job, enforce)
}
fn one_edit(a: &str, b: &str) -> bool {
    let a = a.chars().collect::<Vec<_>>();
    let b = b.chars().collect::<Vec<_>>();
    if a.len().abs_diff(b.len()) > 1 {
        return false;
    }
    if a.len() == b.len() {
        return a.iter().zip(b).filter(|(a, b)| **a != *b).count() <= 1;
    }
    let (short, long) = if a.len() < b.len() { (a, b) } else { (b, a) };
    let (mut i, mut j, mut edits) = (0, 0, 0);
    while i < short.len() && j < long.len() {
        if short[i] == long[j] {
            i += 1;
            j += 1;
        } else {
            edits += 1;
            if edits > 1 {
                return false;
            }
            j += 1;
        }
    }
    true
}
pub fn multi(raw: &str, jobs: &Value, enforce: bool) -> Result<Value> {
    let jobs = jobs.as_object().ok_or("jobs must be object")?;
    let (items, malformed) = json_items(raw);
    let mut grouped: HashMap<String, Vec<Value>> =
        jobs.keys().map(|k| (k.clone(), Vec::new())).collect();
    let mut local: HashMap<String, Vec<Value>> =
        jobs.keys().map(|k| (k.clone(), Vec::new())).collect();
    let mut global = Vec::new();
    for item in items {
        if !item.is_object() {
            global.push(json!({"reason":"non_object"}));
            continue;
        }
        let mut job = if jobs.len() == 1 {
            jobs.keys().next().unwrap().clone()
        } else {
            field(&item, "job_id")
        };
        if !grouped.contains_key(&job) {
            let candidates = jobs
                .keys()
                .filter(|k| !job.is_empty() && one_edit(&job, k))
                .collect::<Vec<_>>();
            if candidates.len() != 1 {
                global.push(json!({"reason":"unknown_or_missing_job_id","job_id":job}));
                continue;
            }
            let resolved = candidates[0].clone();
            local.get_mut(&resolved).unwrap().push(json!({"reason":"job_id_transport_salvage","provider_job_id":job,"resolved_job_id":resolved}));
            job = resolved;
        }
        grouped.get_mut(&job).unwrap().push(item);
    }
    let mut out = json!({});
    for (job, atoms) in jobs {
        let atoms = atoms.as_array().ok_or("atoms must be array")?;
        let mut c = reconcile_items(grouped.remove(job).unwrap(), vec![], atoms, job, enforce)?;
        if !malformed.is_empty() {
            c.invalid
                .push(json!({"reason":"global_malformed_lines","lines":malformed}));
        }
        c.invalid.extend(global.clone());
        c.invalid.extend(local.remove(job).unwrap());
        out[job] = c.json();
    }
    Ok(out)
}

fn decode_item(
    item: &Value,
    indices: &HashMap<String, usize>,
    sources: &HashMap<String, String>,
    result: &mut Coverage,
) -> Option<(Vec<String>, String)> {
    if !item.is_object() {
        result.invalid.push(json!({"reason":"non_object"}));
        return None;
    }
    let legacy = &item["unit_id"];
    let raw = if item["covers"].is_null() && !legacy.is_null() {
        json!([legacy])
    } else {
        item["covers"].clone()
    };
    let Some(ids) = normalize_covers(&raw, indices).filter(|v| !v.is_empty()) else {
        result.invalid.push(json!({"reason":"missing_covers"}));
        return None;
    };
    let Some(text) = item["translation"].as_str().filter(|s| !trim(s).is_empty()) else {
        if let Some(i) = legacy.as_str().filter(|i| indices.contains_key(*i)) {
            result.legacy_empty.push(i.into());
        }
        return None;
    };
    let source = source_scope(&ids, sources);
    let cleaned = salvage(text, &source);
    if !cleaned.safe || !leaks(&cleaned.text, &source).is_empty() {
        result
            .invalid
            .push(issue("forbidden_translation_structure", &ids));
        return None;
    }
    if cleaned.changed {
        result.invalid.push(json!({"reason":"local_translation_salvage","covers":ids,"salvage_reasons":cleaned.reasons}));
    }
    let text = cleaned.text;
    if marker(&text) {
        result
            .invalid
            .push(issue("forbidden_translation_structure", &ids));
        return None;
    }
    if cjk(&text) {
        result.invalid.push(issue("cjk_residue_advisory", &ids));
    }
    if meaningful_target(&source) && !meaningful_target(&text) {
        result.invalid.push(issue("meaningless_translation", &ids));
        return None;
    }
    Some((ids, text))
}

fn validate_claim(
    ids: &[String],
    indices: &HashMap<String, usize>,
    rows: &[Vec<String>],
    enforce: bool,
    result: &mut Coverage,
) -> bool {
    if ids.iter().any(|a| !indices.contains_key(a)) {
        result.invalid.push(issue("unknown_atom_id", ids));
        return false;
    }
    let positions = ids.iter().map(|a| indices[a]).collect::<Vec<_>>();
    if !positions
        .windows(2)
        .all(|p| p[0].checked_add(1) == Some(p[1]))
    {
        result.invalid.push(issue("non_contiguous_coverage", ids));
        return false;
    }
    if enforce && !rows.iter().any(|row| row == ids) {
        result.invalid.push(
            json!({"reason":"render_domain_contract_mismatch","covers":ids,"expected_rows":rows}),
        );
        return false;
    }
    true
}

fn accept_overlap(
    ids: &[String],
    indices: &HashMap<String, usize>,
    used: &HashSet<String>,
    result: &mut Coverage,
) -> bool {
    if ids.iter().any(|a| used.contains(a)) {
        let mut overlap = ids
            .iter()
            .filter(|a| used.contains(*a))
            .cloned()
            .collect::<Vec<_>>();
        overlap.sort_by_key(|a| indices[a]);
        overlap.dedup();
        let previous = result
            .segments
            .iter()
            .map(covered)
            .filter(|s| s.iter().any(|a| overlap.contains(a)))
            .collect::<Vec<_>>();
        result.invalid.push(json!({"reason":"overlapping_coverage_later_segment_rejected","covers":ids,"overlapping_atoms":overlap,"preserved_previous_covers":previous}));
        return false;
    }
    true
}
