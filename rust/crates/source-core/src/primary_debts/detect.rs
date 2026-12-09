//! Original missing/legacy alignment and source-domain completeness rules.
use super::scope::Scope;
use crate::{
    book_text::Result,
    chapter_context::{field, list, string},
    translation_atoms::{domain_rows, meaningful_unit},
};
use serde_json::{json, Value};
use std::collections::HashSet;

fn debt(
    scope: &Scope<'_>,
    job: &str,
    kind: &str,
    ids: &[String],
    text: &str,
    reason: &str,
) -> Value {
    json!({"debt_kind":kind,"job_id":job,"atom_ids":ids,
        "source_texts":scope.values(ids,"source_text"),"current_translation":text,"reason":reason})
}

fn legacy(scope: &Scope<'_>, coverage: &Value, job: &str) -> Vec<Value> {
    let empty = list(&coverage["legacy_empty_atom_ids"])
        .iter()
        .map(string)
        .collect::<HashSet<_>>();
    let missing = list(&coverage["missing_atom_ids"])
        .iter()
        .map(string)
        .collect::<HashSet<_>>();
    let mut out = Vec::new();
    let mut index = 0;
    while index < scope.atoms.len() {
        let id = field(&scope.atoms[index], "atom_id");
        if !empty.contains(&id) || !missing.contains(&id) {
            index += 1;
            continue;
        }
        let start = index;
        index += 1;
        while index < scope.atoms.len() {
            let id = field(&scope.atoms[index], "atom_id");
            if !empty.contains(&id) || !missing.contains(&id) {
                break;
            }
            index += 1;
        }
        if let Some(left) = start.checked_sub(1) {
            let id = field(&scope.atoms[left], "atom_id");
            if let Some(segment) = scope
                .segments
                .get(&id)
                .filter(|s| list(&s["covers"]).len() == 1)
            {
                out.push(debt(
                    scope,
                    job,
                    "alignment",
                    &scope.window(left, index - 1),
                    &field(segment, "translation"),
                    "legacy_empty_after_translated_neighbor_realign",
                ));
            }
        }
    }
    out
}

fn valid_domain(scope: &Scope<'_>, ids: &[String]) -> bool {
    let set = ids.iter().cloned().collect::<HashSet<_>>();
    ids.iter().all(|id| {
        scope.segments.get(id).is_some_and(|segment| {
            list(&segment["covers"])
                .iter()
                .all(|id| set.contains(&string(id)))
        })
    })
}

fn completeness(scope: &Scope<'_>, job: &str) -> Vec<Value> {
    let mut out = Vec::new();
    for row in domain_rows(scope.atoms) {
        let ids = list(&row[1]).iter().map(string).collect::<Vec<_>>();
        if !valid_domain(scope, &ids) {
            continue;
        }
        let source = scope
            .values(&ids, "source_text")
            .iter()
            .map(string)
            .collect::<String>();
        let source = source.trim();
        let target = scope.target(&ids, "");
        let target = target.trim();
        let (source_len, target_len) = (source.chars().count(), target.chars().count());
        let reason = if !source.is_empty() && !meaningful_unit(source, target) {
            "covered_render_domain_has_no_meaningful_translation".to_owned()
        } else if source_len >= 40 && (target_len as f64) < source_len as f64 * 0.25 {
            format!("covered_render_domain_too_short:{target_len}/{source_len}")
        } else {
            continue;
        };
        out.push(debt(scope, job, "completeness", &ids, target, &reason));
    }
    out
}

pub(super) fn collect(result: &Value, scope: &Scope<'_>) -> Result<Vec<Value>> {
    let coverage = &result["coverage"];
    let job = field(coverage, "job_id");
    let raw = list(&result["debts"]);
    let legacy = legacy(scope, coverage, &job);
    let aligned = legacy
        .iter()
        .flat_map(|d| list(&d["atom_ids"]).iter().map(string))
        .collect::<HashSet<_>>();
    let mut out = raw
        .iter()
        .filter(|d| d["debt_kind"] != "missing")
        .cloned()
        .collect::<Vec<_>>();
    out.extend(legacy);
    for missing in raw.iter().filter(|d| d["debt_kind"] == "missing") {
        let ids = scope.ids(missing)?;
        if !aligned.contains(&ids[0]) {
            out.push(missing.clone());
        }
    }
    if out.is_empty() && list(&coverage["missing_atom_ids"]).is_empty() {
        out.extend(completeness(scope, &job));
    }
    Ok(out)
}
