//! Exact coverage, DOM boundary and deterministic salvage for a single debt.
use super::guards::{covers, echo, meaningful};
use crate::{
    chapter_context::{field, first, list, string},
    translation_salvage::{leaks, salvage},
};
use serde_json::{json, Value};
use std::collections::HashSet;

type Validation<T> = std::result::Result<T, String>;

struct Scope<'a> {
    payload: &'a Value,
    id: String,
    kind: &'a str,
    ids: Vec<String>,
    sources: Vec<String>,
    domains: Vec<String>,
}

impl<'a> Scope<'a> {
    fn new(work: &'a Value, kind: &'a str) -> Self {
        let payload = &work["payload"];
        let strings = |key: &str| list(&payload[key]).iter().map(string).collect::<Vec<_>>();
        Self {
            payload,
            id: field(work, "work_id"),
            kind,
            ids: strings("atom_ids"),
            sources: strings("source_texts"),
            domains: strings("render_domain_ids"),
        }
    }

    fn source(&self, ids: &[String]) -> String {
        ids.iter()
            .filter_map(|id| self.ids.iter().position(|v| v == id))
            .filter_map(|index| self.sources.get(index))
            .map(String::as_str)
            .collect()
    }

    fn domain_ok(&self, ids: &[String]) -> bool {
        if ids.len() <= 1 || self.domains.len() != self.ids.len() {
            return true;
        }
        let domains: HashSet<_> = ids
            .iter()
            .filter_map(|id| self.ids.iter().position(|v| v == id))
            .filter_map(|index| self.domains.get(index))
            .collect();
        domains.len() == 1 && domains.iter().all(|domain| !domain.is_empty())
    }

    fn echoes(&self, text: &str, source: &str) -> bool {
        ["left", "right"].iter().any(|side| {
            let source_key = format!("{side}_source_context");
            let legacy_key = format!("{side}_context");
            let target_key = format!("{side}_target_context");
            echo(
                text,
                &field(self.payload, &target_key),
                &first(self.payload, &[&source_key, &legacy_key], ""),
                source,
            )
        })
    }
}

fn python_ids(ids: &[String], limit: usize) -> String {
    let quoted = ids
        .iter()
        .take(limit)
        .map(|id| format!("'{}'", id.replace('\\', "\\\\").replace('\'', "\\'")))
        .collect::<Vec<_>>();
    format!("[{}]", quoted.join(", "))
}

fn check_segment(segment: &Value, scope: &Scope<'_>) -> Validation<(Vec<String>, String, bool)> {
    if !segment.is_object() {
        return Err("INVALID_SEGMENT_OBJECT: segment должен быть JSON object".into());
    }
    let ids = covers(segment);
    if ids.is_empty() {
        return Err("COVERAGE_EMPTY: segment не содержит covers".into());
    }
    let unknown: Vec<_> = ids
        .iter()
        .filter(|id| !scope.ids.contains(id))
        .cloned()
        .collect();
    if !unknown.is_empty() {
        return Err(format!(
            "COVERAGE_UNKNOWN_ATOM: неизвестные atom_id={}",
            python_ids(&unknown, 4)
        ));
    }
    let Some(text) = segment["translation"]
        .as_str()
        .filter(|s| !s.trim().is_empty())
    else {
        return Err("EMPTY_TRANSLATION: segment не содержит непустой translation".into());
    };
    if scope.kind == "alignment" && ids.len() != 1 {
        return Err(
            "ALIGNMENT_MULTI_COVER: alignment segment должен покрывать ровно один atom_id".into(),
        );
    }
    if !scope.domain_ok(&ids) {
        return Err("RENDER_DOMAIN_MERGE: repair segment пересекает hard DOM boundary".into());
    }
    let source = scope.source(&ids);
    let clean = salvage(text, &source);
    if !clean.safe || clean.text.trim().is_empty() || !leaks(&clean.text, &source).is_empty() {
        return Err("MARKUP_LEAK: deterministic salvage не доказал чистый text atom".into());
    }
    if meaningful(&source) && !meaningful(&clean.text) {
        return Err("MEANINGLESS_TRANSLATION: repair потерял смысловой текст source scope".into());
    }
    if scope.echoes(&clean.text, &source) {
        return Err(
            "CONTEXT_ECHO: repair повторяет read-only соседний target вместо замены своего scope"
                .into(),
        );
    }
    Ok((ids, clean.text, clean.changed))
}

pub(super) fn validate(item: &Value, work: &Value, kind: &str) -> Validation<Value> {
    let segments = list(&item["segments"]);
    if segments.is_empty() {
        return Err("SEGMENTS_MISSING: segments отсутствуют".into());
    }
    let scope = Scope::new(work, kind);
    let mut normalized = Vec::new();
    let mut covered = Vec::new();
    let mut salvaged = 0;
    for (index, segment) in segments.iter().enumerate() {
        let (ids, text, changed) = check_segment(segment, &scope)?;
        let id = field(segment, "segment_id");
        let id = if id.is_empty() {
            format!("{}-s{index:03}", scope.id)
        } else {
            id
        };
        covered.extend(ids.iter().cloned());
        normalized.push(json!({"segment_id":id,"covers":ids,"translation":text}));
        salvaged += usize::from(changed);
    }
    let seen: HashSet<_> = covered.iter().collect();
    if covered.len() != seen.len() {
        return Err("DUPLICATE_COVERAGE: один atom_id покрыт больше одного раза".into());
    }
    let missing: Vec<_> = scope
        .ids
        .iter()
        .filter(|id| !seen.contains(id))
        .cloned()
        .collect();
    if !missing.is_empty() {
        return Err(format!(
            "COVERAGE_MISMATCH: missing atom_id={}",
            python_ids(&missing, 6)
        ));
    }
    Ok(
        json!({"atom_ids":scope.ids,"segments":normalized,"local_salvage_count":salvaged,
        "scope_hash":field(scope.payload,"scope_hash")}),
    )
}
