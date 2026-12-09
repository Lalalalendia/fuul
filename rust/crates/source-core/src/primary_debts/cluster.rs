//! Bounded structural phase-shift window, as in CoverageOperations.
use super::scope::Scope;
use crate::{
    book_text::Result,
    chapter_context::{field, list, string},
};
use serde_json::{json, Value};
use std::collections::HashSet;

struct Window {
    left: usize,
    right: usize,
    debts: Vec<Value>,
}

fn bounds(scope: &Scope<'_>, debt: &Value) -> Result<(usize, usize)> {
    let ids = scope.ids(debt)?;
    Ok((
        scope.positions[&ids[0]],
        scope.positions[ids.last().ok_or("empty debt")?],
    ))
}

fn flush(scope: &Scope<'_>, window: Window) -> Value {
    if window.debts.len() == 1 {
        return window.debts.into_iter().next().expect("nonempty window");
    }
    let ids = scope.window(window.left, window.right);
    let originals = window
        .debts
        .iter()
        .flat_map(|debt| list(&debt["atom_ids"]).iter().map(string))
        .collect::<HashSet<_>>();
    let sources = window
        .debts
        .iter()
        .map(|debt| {
            json!({"debt_kind":debt["debt_kind"],
        "atom_ids":debt["atom_ids"],"reason":field(debt,"reason")})
        })
        .collect::<Vec<_>>();
    let text = scope.target(&ids, "\n");
    let text = if text.is_empty() {
        window
            .debts
            .iter()
            .map(|d| field(d, "current_translation"))
            .filter(|t| !t.trim().is_empty())
            .map(|t| t.trim().to_owned())
            .collect::<Vec<_>>()
            .join("\n")
    } else {
        text
    };
    json!({"debt_kind":"alignment","job_id":window.debts[0]["job_id"],
        "atom_ids":ids,"source_texts":scope.values(&ids,"source_text"),
        "current_translation":text,"reason":"clustered_structural_phase_shift_window",
        "phase_shift_window":{"strategy":"bounded_structural_phase_shift_window","source_debts":sources,
            "added_atom_ids":ids.iter().filter(|id| !originals.contains(*id)).collect::<Vec<_>>(),
            "max_gap_atoms":1,"max_atoms":12,"max_source_chars":2400}})
}

pub(super) fn coalesce(scope: &Scope<'_>, debts: Vec<Value>) -> Result<Vec<Value>> {
    let mut structural = Vec::new();
    let mut other = Vec::new();
    for debt in debts {
        let (left, right) = bounds(scope, &debt)?;
        if matches!(debt["debt_kind"].as_str(), Some("missing" | "alignment")) {
            structural.push((left, right, debt));
        } else {
            other.push((left, debt));
        }
    }
    if structural.len() <= 1 {
        // Original preserves input order in the single structural case;
        // the caller retains it before invoking this function.
        other.extend(structural.into_iter().map(|(left, _, debt)| (left, debt)));
        return Ok(other.into_iter().map(|(_, debt)| debt).collect());
    }
    structural.sort_by_key(|(left, _, _)| *left);
    let mut active: Option<Window> = None;
    for (left, right, debt) in structural {
        if let Some(window) = active.as_mut() {
            let end = window.right.max(right);
            if left <= window.right.saturating_add(2) && scope.fits(&scope.window(window.left, end))
            {
                window.right = end;
                window.debts.push(debt);
                continue;
            }
        }
        if let Some(window) = active.take() {
            other.push((window.left, flush(scope, window)));
        }
        active = Some(Window {
            left,
            right,
            debts: vec![debt],
        });
    }
    if let Some(window) = active {
        other.push((window.left, flush(scope, window)));
    }
    other.sort_by_key(|(left, _)| *left);
    Ok(other.into_iter().map(|(_, debt)| debt).collect())
}
