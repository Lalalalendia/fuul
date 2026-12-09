//! Original one-debt completeness stabilization, with right-neighbor
//! preference when both sides do not fit the editable window.
use super::{
    context::{neighbor, sides},
    scope::Scope,
};
use crate::{
    book_text::Result,
    chapter_context::{field, list, string},
};
use serde_json::{json, Value};
use std::collections::HashSet;

fn candidate_ids(left: &Value, base: &[String], right: &Value) -> Vec<String> {
    list(&left["atom_ids"])
        .iter()
        .map(string)
        .chain(base.iter().cloned())
        .chain(list(&right["atom_ids"]).iter().map(string))
        .collect()
}

fn fits(scope: &Scope<'_>, ids: &[String]) -> bool {
    ids.iter().collect::<HashSet<_>>().len() == ids.len() && scope.fits(ids)
}

pub(super) fn expand(scope: &Scope<'_>, debt: &mut Value) -> Result<()> {
    let reason = field(debt, "reason");
    if debt["debt_kind"] != "completeness"
        || !(reason == "adjacent_target_contamination_suspected"
            || reason == "covered_render_domain_has_no_meaningful_translation"
            || reason.starts_with("covered_render_domain_too_short:"))
    {
        return Ok(());
    }
    let original = scope.ids(debt)?;
    let own = original.iter().cloned().collect::<HashSet<_>>();
    let (left, right) = sides(scope, &original)?;
    let left = neighbor(scope, left, &own).unwrap_or(Value::Null);
    let right = neighbor(scope, right, &own).unwrap_or(Value::Null);
    let variants = [
        candidate_ids(&left, &original, &right),
        candidate_ids(&Value::Null, &original, &right),
        candidate_ids(&left, &original, &Value::Null),
    ];
    let Some(ids) = variants
        .into_iter()
        .find(|ids| ids.len() > original.len() && fits(scope, ids))
    else {
        return Ok(());
    };
    debt["completeness_stabilization"] = json!({"strategy":"bounded_neighbor_retranslation",
        "trigger_reason":reason,"original_atom_ids":original,
        "added_atom_ids":ids.iter().filter(|id| !own.contains(*id)).collect::<Vec<_>>(),
        "max_atoms":12,"max_source_chars":2400});
    debt["current_translation"] = json!(scope.target(&ids, "\n"));
    debt["source_texts"] = json!(scope.values(&ids, "source_text"));
    debt["atom_ids"] = json!(ids);
    Ok(())
}
