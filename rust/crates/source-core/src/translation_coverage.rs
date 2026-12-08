//! Explicit source-owned coverage. Provider claims are reconciled per job;
//! a malformed response never transfers ownership of another chapter's text.
use crate::{
    book_text::{py_space, trim, Result},
    chapter_context::{field, list, sha, string},
    translation_atoms::{domain_rows, meaningful_target},
    translation_salvage::{leaks, salvage},
};
use regex::Regex;
use serde_json::{json, Value};
use std::{
    collections::{BTreeSet, HashMap, HashSet},
    sync::OnceLock,
};
fn id(v: &Value) -> String {
    field(v, "atom_id")
}
fn strings(v: &Value) -> Vec<String> {
    list(v).iter().map(string).collect()
}
fn covered(s: &Value) -> Vec<String> {
    strings(&s["covers"])
}
fn default(v: &Value, k: &str, d: &str) -> String {
    let s = field(v, k);
    if s.is_empty() {
        d.into()
    } else {
        s
    }
}
fn position(a: &Value) -> i64 {
    a["order"].as_i64().unwrap_or(0)
}
fn json_items(raw: &str) -> (Vec<Value>, Vec<usize>) {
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
                    items.push(v);
                    continue;
                }
            }
        }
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
        if valid && adjacent.len() > 1 {
            items.extend(adjacent);
        } else {
            malformed.push(i + 1);
        }
    }
    (items, malformed)
}
#[derive(Debug, Clone)]
pub struct Coverage {
    pub job: String,
    pub atoms: Vec<Value>,
    pub segments: Vec<Value>,
    pub missing: Vec<String>,
    pub invalid: Vec<Value>,
    pub legacy_empty: Vec<String>,
}
impl Coverage {
    fn new(job: &str, atoms: &[Value]) -> Self {
        Self {
            job: job.into(),
            atoms: atoms.to_vec(),
            segments: vec![],
            missing: vec![],
            invalid: vec![],
            legacy_empty: vec![],
        }
    }
    pub fn json(&self) -> Value {
        json!({"job_id":self.job,"atoms":self.atoms,"segments":self.segments,"missing_atom_ids":self.missing,"invalid_segments":self.invalid,"legacy_empty_atom_ids":self.legacy_empty})
    }
    fn update_missing(&mut self) {
        let used = self
            .segments
            .iter()
            .flat_map(covered)
            .collect::<HashSet<_>>();
        self.missing = self
            .atoms
            .iter()
            .map(id)
            .filter(|a| !used.contains(a))
            .collect();
    }
    pub fn complete(&self) -> bool {
        self.missing.is_empty()
    }
    pub fn domain_complete(&self) -> bool {
        self.complete()
            && self.segments.iter().map(covered).collect::<Vec<_>>() == contract(&self.atoms)
    }
}
fn validate_atoms(atoms: &[Value], job: &str) -> Result<()> {
    let mut seen = HashSet::new();
    for a in atoms {
        let id = id(a);
        if id.is_empty() || !seen.insert(id) || field(a, "job_id") != job {
            return Err("INTERNAL_SCOPE_MISMATCH: duplicate/empty atom or wrong job".into());
        }
    }
    Ok(())
}
fn contract(atoms: &[Value]) -> Vec<Vec<String>> {
    domain_rows(atoms).iter().map(|r| strings(&r[1])).collect()
}
fn index(atoms: &[Value]) -> HashMap<String, usize> {
    atoms.iter().enumerate().map(|(i, a)| (id(a), i)).collect()
}
fn sources(atoms: &[Value]) -> HashMap<String, String> {
    atoms
        .iter()
        .map(|a| (id(a), field(a, "source_text")))
        .collect()
}
fn source_scope(ids: &[String], sources: &HashMap<String, String>) -> String {
    ids.iter()
        .filter_map(|id| sources.get(id).map(String::as_str))
        .collect()
}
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
fn segment(job: &str, id: &str, covers: &[String], text: &str, origin: &str) -> Value {
    json!({"job_id":job,"segment_id":id,"covers":covers,"translation":text,"origin":origin})
}
fn issue(reason: &str, covers: &[String]) -> Value {
    json!({"reason":reason,"covers":covers})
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
        if !item.is_object() {
            result.invalid.push(json!({"reason":"non_object"}));
            continue;
        }
        let legacy = &item["unit_id"];
        let raw = if item["covers"].is_null() && !legacy.is_null() {
            json!([legacy])
        } else {
            item["covers"].clone()
        };
        let Some(ids) = normalize_covers(&raw, &indices).filter(|v| !v.is_empty()) else {
            result.invalid.push(json!({"reason":"missing_covers"}));
            continue;
        };
        let Some(text) = item["translation"].as_str().filter(|s| !trim(s).is_empty()) else {
            if let Some(i) = legacy.as_str().filter(|i| indices.contains_key(*i)) {
                result.legacy_empty.push(i.into());
            }
            continue;
        };
        let source = source_scope(&ids, &sources);
        let cleaned = salvage(text, &source);
        if !cleaned.safe || !leaks(&cleaned.text, &source).is_empty() {
            result
                .invalid
                .push(issue("forbidden_translation_structure", &ids));
            continue;
        }
        if cleaned.changed {
            result.invalid.push(json!({"reason":"local_translation_salvage","covers":ids,"salvage_reasons":cleaned.reasons}));
        }
        let text = cleaned.text;
        if marker(&text) {
            result
                .invalid
                .push(issue("forbidden_translation_structure", &ids));
            continue;
        }
        if cjk(&text) {
            result.invalid.push(issue("cjk_residue_advisory", &ids));
        }
        if meaningful_target(&source) && !meaningful_target(&text) {
            result.invalid.push(issue("meaningless_translation", &ids));
            continue;
        }
        if ids.iter().any(|a| !indices.contains_key(a)) {
            result.invalid.push(issue("unknown_atom_id", &ids));
            continue;
        }
        let positions = ids.iter().map(|a| indices[a]).collect::<Vec<_>>();
        if !positions
            .windows(2)
            .all(|p| p[0].checked_add(1) == Some(p[1]))
        {
            result.invalid.push(issue("non_contiguous_coverage", &ids));
            continue;
        }
        if enforce && !rows.contains(&ids) {
            result.invalid.push(json!({"reason":"render_domain_contract_mismatch","covers":ids,"expected_rows":rows}));
            continue;
        }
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
fn identity(atom: &Value, job: bool) -> Value {
    let mut out = json!({"atom_id":id(atom),"source_hash":sha(&field(atom,"source_text")),"order":position(atom),"chapter_id":field(atom,"chapter_id"),"render_domain_id":field(atom,"render_domain_id"),"source_unit_id":atom["source_unit_id"]});
    if job {
        out["job_id"] = json!(field(atom, "job_id"));
    }
    out
}
pub fn assert_scope(c: &Coverage, expected: &[Value]) -> Result<()> {
    let job = expected
        .first()
        .map(|a| field(a, "job_id"))
        .unwrap_or_else(|| c.job.clone());
    validate_atoms(expected, &job)?;
    if c.job != job
        || c.atoms
            .iter()
            .map(|a| identity(a, true))
            .collect::<Vec<_>>()
            != expected
                .iter()
                .map(|a| identity(a, true))
                .collect::<Vec<_>>()
        || c.segments.iter().any(|s| field(s, "job_id") != job)
    {
        return Err("INTERNAL_SCOPE_MISMATCH: coverage source/job scope".into());
    }
    Ok(())
}
pub fn rebind(c: &Coverage, expected: &[Value]) -> Result<Coverage> {
    if c.atoms
        .iter()
        .map(|a| identity(a, false))
        .collect::<Vec<_>>()
        != expected
            .iter()
            .map(|a| identity(a, false))
            .collect::<Vec<_>>()
    {
        return Err("INTERNAL_SCOPE_MISMATCH: provider coverage provenance".into());
    }
    let mut out = c.clone();
    out.job = expected
        .first()
        .map(|a| field(a, "job_id"))
        .unwrap_or_else(|| c.job.clone());
    out.atoms = expected.to_vec();
    for s in &mut out.segments {
        s["job_id"] = json!(out.job);
    }
    assert_scope(&out, expected)?;
    Ok(out)
}
fn atom_scope(atoms: &[Value]) -> Vec<Value> {
    atoms.iter().map(|a|json!({"atom_id":id(a),"source_hash":&sha(&field(a,"source_text"))[..16],"render_domain_id":field(a,"render_domain_id"),"source_unit_id":a["source_unit_id"]})).collect()
}
fn scope_hash(scope: &[Value]) -> String {
    sha(&json!(scope).to_string())
}
pub fn checkpoint(c: &Coverage) -> Value {
    let scope = atom_scope(&c.atoms);
    json!({"job_id":c.job,"atom_scope":scope,"scope_hash":scope_hash(&scope),"segments":c.segments,"missing_atom_ids":c.missing,"legacy_empty_atom_ids":c.legacy_empty})
}
pub fn restore(payload: &Value, atoms: &[Value]) -> Result<Coverage> {
    let expected = atom_scope(atoms);
    let expected_ids = atoms.iter().map(id).collect::<HashSet<_>>();
    if let Some(scope) = payload["atom_scope"].as_array() {
        let stored = field(payload, "scope_hash");
        if *scope != expected || (!stored.is_empty() && stored != scope_hash(scope)) {
            return Err("coverage checkpoint atom scope mismatch".into());
        }
    } else {
        let declared = list(&payload["segments"])
            .iter()
            .filter(|s| s.is_object())
            .flat_map(covered)
            .chain(strings(&payload["missing_atom_ids"]))
            .chain(strings(&payload["legacy_empty_atom_ids"]))
            .collect::<HashSet<_>>();
        if !declared.is_empty() && declared != expected_ids {
            return Err("legacy checkpoint atom universe mismatch".into());
        }
    }
    let job = default(
        payload,
        "job_id",
        &atoms
            .first()
            .map(|a| field(a, "job_id"))
            .unwrap_or_else(|| "j0".into()),
    );
    validate_atoms(atoms, &job)?;
    let mut c = Coverage::new(&job, atoms);
    let mut seen = HashSet::new();
    for s in list(&payload["segments"]).iter().filter(|s| s.is_object()) {
        let ids = covered(s);
        let owner = default(s, "job_id", &job);
        // Additional corruption guard: overlapping/empty segments cannot
        // constitute the promised exactly-once source coverage.
        if owner != job
            || ids.is_empty()
            || ids
                .iter()
                .any(|a| !expected_ids.contains(a) || !seen.insert(a.clone()))
        {
            return Err("checkpoint segment outside scope or overlapping".into());
        }
        c.segments.push(segment(
            &owner,
            &field(s, "segment_id"),
            &ids,
            &field(s, "translation"),
            &default(s, "origin", "translation"),
        ));
    }
    c.legacy_empty = strings(&payload["legacy_empty_atom_ids"]);
    c.update_missing();
    Ok(c)
}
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
fn segment_identity(document: &str, ids: &[String]) -> String {
    let mut identity = document.to_owned();
    for id in ids {
        identity.push('\0');
        identity.push_str(id);
    }
    sha(&identity)[..20].to_owned()
}
pub fn provenance(c: &Coverage, document: &str, ids: Option<&[Value]>) -> Result<Vec<Value>> {
    if document.is_empty() {
        return Ok(Vec::new());
    }
    if ids.is_some_and(|ids| ids.len() != c.atoms.len()) {
        return Err("source_unit_ids must cover atoms 1:1".into());
    }
    let by_id = c
        .atoms
        .iter()
        .map(|a| (id(a), a))
        .collect::<HashMap<_, _>>();
    let source_ids = c
        .atoms
        .iter()
        .enumerate()
        .map(|(i, a)| {
            (
                id(a),
                ids.map(|v| string(&v[i]))
                    .unwrap_or_else(|| default(a, "source_unit_id", &format!("{document}:{i:06}"))),
            )
        })
        .collect::<HashMap<_, _>>();
    let mut out = Vec::new();
    for s in &c.segments {
        let covers = covered(s);
        let source_ids_for_segment = covers
            .iter()
            .map(|a| {
                source_ids
                    .get(a)
                    .cloned()
                    .ok_or("provenance atom outside scope")
            })
            .collect::<std::result::Result<Vec<_>, _>>()?;
        let hash = segment_identity(document, &source_ids_for_segment);
        let slot = format!("TGT_SEG_{hash}");
        let fragment = format!("TFR_SEG_{hash}");
        let kind = if covers.len() > 1 { "MERGED" } else { "EXACT" };
        for (i, a) in covers.iter().enumerate() {
            let atom = by_id.get(a).ok_or("missing source atom")?;
            out.push(json!({"source_unit_id":source_ids[a],"target_slot_id":slot,"target_fragment_id":fragment,"source_text":field(atom,"source_text"),"translated_text":field(s,"translation"),"alignment_kind":kind,"origin":field(s,"origin"),"source_hash_short":"","target_dom_path":format!("{fragment}:{}",field(atom,"render_domain_id")),"part_index":i,"part_count":covers.len(),"marker_repair":{"kind":"explicit_coverage","changed":false,"runs":[]}}));
        }
    }
    Ok(out)
}
pub fn normalize_provenance(items: &[Value], document: &str) -> Result<Vec<Value>> {
    if items.is_empty() || document.is_empty() {
        return Ok(items.to_vec());
    }
    let mut groups: Vec<Vec<Value>> = Vec::new();
    let mut current: Vec<Value> = Vec::new();
    for item in items {
        let part = item["part_index"].as_i64().unwrap_or(0);
        let count = item["part_count"].as_i64().unwrap_or(1).max(1);
        let same = !current.is_empty()
            && part == current.len() as i64
            && count == current[0]["part_count"].as_i64().unwrap_or(1)
            && ["target_fragment_id", "target_slot_id", "translated_text"]
                .iter()
                .all(|k| item[*k] == current[0][*k]);
        if !current.is_empty() && !same {
            groups.push(std::mem::take(&mut current));
        }
        current.push(item.clone());
    }
    if !current.is_empty() {
        groups.push(current);
    }
    let mut out = Vec::new();
    for group in groups {
        let ids = group
            .iter()
            .map(|a| field(a, "source_unit_id"))
            .collect::<Vec<_>>();
        if ids.iter().any(|s| s.is_empty()) {
            return Err("empty source_unit_id in provenance".into());
        }
        let hash = segment_identity(document, &ids);
        let slot = format!("TGT_SEG_{hash}");
        let fragment = format!("TFR_SEG_{hash}");
        for mut item in group {
            let path = field(&item, "target_dom_path");
            let path = if path.starts_with("TFR_SEG_") || path.starts_with("TFR_LEGACY_") {
                path.split_once(':').map(|x| x.1).unwrap_or(&path)
            } else {
                &path
            };
            item["target_slot_id"] = json!(slot);
            item["target_fragment_id"] = json!(fragment);
            item["target_dom_path"] = json!(if path.is_empty() {
                fragment.clone()
            } else {
                format!("{fragment}:{path}")
            });
            out.push(item);
        }
    }
    Ok(out)
}
