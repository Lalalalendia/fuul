//! Bilingual read-only neighbors and one bounded exact segment expansion.
use super::scope::Scope;
use crate::{
    book_text::Result,
    chapter_context::{field, list, string},
};
use serde_json::{json, Value};
use std::collections::HashSet;

pub(super) fn neighbor(
    scope: &Scope<'_>,
    index: Option<usize>,
    forbidden: &HashSet<String>,
) -> Option<Value> {
    let atom = scope.atoms.get(index?)?;
    let segment = scope.segments.get(&field(atom, "atom_id"))?;
    let ids = list(&segment["covers"])
        .iter()
        .map(string)
        .collect::<Vec<_>>();
    if ids.is_empty() || ids.iter().any(|id| forbidden.contains(id)) {
        return None;
    }
    let text = field(segment, "translation");
    if text.trim().is_empty() {
        return None;
    }
    Some(
        json!({"atom_ids":ids,"source_texts":scope.values(&ids,"source_text"),"target_translation":text}),
    )
}

fn source_at(scope: &Scope<'_>, index: Option<usize>) -> String {
    index
        .and_then(|i| scope.atoms.get(i))
        .map_or_else(String::new, |atom| field(atom, "source_text"))
}

fn sources(segment: &Value) -> String {
    list(&segment["source_texts"]).iter().map(string).collect()
}

pub(super) fn sides(scope: &Scope<'_>, ids: &[String]) -> Result<(Option<usize>, Option<usize>)> {
    let first = *scope
        .positions
        .get(ids.first().ok_or("empty debt scope")?)
        .ok_or("unknown atom")?;
    let last = *scope
        .positions
        .get(ids.last().ok_or("empty debt scope")?)
        .ok_or("unknown atom")?;
    Ok((
        first.checked_sub(1),
        last.checked_add(1).filter(|i| *i < scope.atoms.len()),
    ))
}

pub(super) fn attach(
    scope: &Scope<'_>,
    ids: &[String],
    occupied: &HashSet<String>,
    kind: &str,
    payload: &mut Value,
) -> Result<()> {
    let (left, right) = sides(scope, ids)?;
    let own = ids.iter().cloned().collect::<HashSet<_>>();
    for (side, index) in [("left", left), ("right", right)] {
        let source = source_at(scope, index);
        let target = neighbor(scope, index, &own)
            .map_or_else(String::new, |v| field(&v, "target_translation"));
        payload[format!("{side}_context")] = json!(source);
        payload[format!("{side}_source_context")] = json!(source);
        payload[format!("{side}_target_context")] = json!(target);
    }
    if matches!(kind, "alignment" | "missing") {
        expansion(scope, ids, occupied, kind, payload, left, right)?;
    }
    Ok(())
}

fn expansion(
    scope: &Scope<'_>,
    ids: &[String],
    occupied: &HashSet<String>,
    kind: &str,
    payload: &mut Value,
    left: Option<usize>,
    right: Option<usize>,
) -> Result<()> {
    let left = neighbor(scope, left, occupied).unwrap_or(Value::Null);
    let mut right = neighbor(scope, right, occupied).unwrap_or(Value::Null);
    let left_ids = list(&left["atom_ids"]);
    if list(&right["atom_ids"])
        .iter()
        .any(|id| left_ids.contains(id))
    {
        right = Value::Null;
    }
    if left.is_null() && right.is_null() {
        return Ok(());
    }
    let mut expanded = list(&left["atom_ids"])
        .iter()
        .map(string)
        .collect::<Vec<_>>();
    expanded.extend_from_slice(ids);
    expanded.extend(list(&right["atom_ids"]).iter().map(string));
    let (l, r) = sides(scope, &expanded)?;
    let forbidden = expanded.into_iter().collect::<HashSet<_>>();
    let outer_left = neighbor(scope, l, &forbidden).unwrap_or(Value::Null);
    let outer_right = neighbor(scope, r, &forbidden).unwrap_or(Value::Null);
    payload[format!("{kind}_expansion")] = json!({"left":left,"right":right,
        "outer_left_source_context":sources(&outer_left),"outer_left_target_context":field(&outer_left,"target_translation"),
        "outer_right_source_context":sources(&outer_right),"outer_right_target_context":field(&outer_right,"target_translation")});
    Ok(())
}
