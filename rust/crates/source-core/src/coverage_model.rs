//! Shared source-owned coverage representation and identity helpers.
use crate::{
    book_text::Result,
    chapter_context::{field, list, string},
    translation_atoms::domain_rows,
};
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};

pub(crate) fn id(v: &Value) -> String {
    field(v, "atom_id")
}
pub(crate) fn strings(v: &Value) -> Vec<String> {
    list(v).iter().map(string).collect()
}
pub(crate) fn covered(s: &Value) -> Vec<String> {
    strings(&s["covers"])
}
pub(crate) fn default(v: &Value, k: &str, d: &str) -> String {
    let s = field(v, k);
    if s.is_empty() {
        d.into()
    } else {
        s
    }
}
pub(crate) fn position(a: &Value) -> i64 {
    a["order"].as_i64().unwrap_or(0)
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
    pub(crate) fn new(job: &str, atoms: &[Value]) -> Self {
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
    pub(crate) fn update_missing(&mut self) {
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
pub(crate) fn validate_atoms(atoms: &[Value], job: &str) -> Result<()> {
    let mut seen = HashSet::new();
    for a in atoms {
        let id = id(a);
        if id.is_empty() || !seen.insert(id) || field(a, "job_id") != job {
            return Err("INTERNAL_SCOPE_MISMATCH: duplicate/empty atom or wrong job".into());
        }
    }
    Ok(())
}
pub(crate) fn contract(atoms: &[Value]) -> Vec<Vec<String>> {
    domain_rows(atoms).iter().map(|r| strings(&r[1])).collect()
}
pub(crate) fn index(atoms: &[Value]) -> HashMap<String, usize> {
    atoms.iter().enumerate().map(|(i, a)| (id(a), i)).collect()
}
pub(crate) fn sources(atoms: &[Value]) -> HashMap<String, String> {
    atoms
        .iter()
        .map(|a| (id(a), field(a, "source_text")))
        .collect()
}
pub(crate) fn source_scope(ids: &[String], sources: &HashMap<String, String>) -> String {
    ids.iter()
        .filter_map(|id| sources.get(id).map(String::as_str))
        .collect()
}
pub(crate) fn segment(job: &str, id: &str, covers: &[String], text: &str, origin: &str) -> Value {
    json!({"job_id":job,"segment_id":id,"covers":covers,"translation":text,"origin":origin})
}
pub(crate) fn issue(reason: &str, covers: &[String]) -> Value {
    json!({"reason":reason,"covers":covers})
}
