//! Build original one-to-many alignment edges from the full marked target DOM.
use super::completeness::{canonicalize, validate_completeness};
use crate::{
    book_text::{trim, Result},
    chapter_context::sha,
    html_dom::{Fragment, Kind},
    html_slots::visible_slots,
    publication_gate,
};
use regex::Regex;
use serde_json::{json, Value};
use std::{collections::HashMap, sync::OnceLock};

fn patterns() -> &'static (Regex, Regex) {
    static RE: OnceLock<(Regex, Regex)> = OnceLock::new();
    RE.get_or_init(|| {
        (
            Regex::new(r"^\s*TSEG_([0-9]{6})\s*$").unwrap(),
            Regex::new(r"^\s*TSRC_[0-9a-fA-F]{12}\s*$").unwrap(),
        )
    })
}

fn id(kind: &Kind) -> Option<usize> {
    let Kind::Comment(text) = kind else {
        return None;
    };
    patterns().0.captures(text)?[1].parse().ok()
}

fn exact_source(marked: &str) -> Result<Vec<String>> {
    let dom = Fragment::parse(marked, true);
    let mut units = Vec::new();
    for index in dom.order(0) {
        let Some(marker) = id(&dom.nodes[index].kind) else {
            continue;
        };
        if marker != units.len() {
            return Err("noncanonical source marker order".into());
        }
        let parent = dom.nodes[index]
            .parent
            .ok_or("source marker parent missing")?;
        let siblings = &dom.nodes[parent].children;
        let offset = siblings
            .iter()
            .position(|&s| s == index)
            .ok_or("source marker sibling missing")?;
        let next = *siblings
            .get(offset + 1)
            .ok_or("source marker text missing")?;
        let text_index = if matches!(&dom.nodes[next].kind, Kind::Comment(s) if patterns().1.is_match(s))
        {
            *siblings
                .get(offset + 2)
                .ok_or("source marker text missing")?
        } else {
            next
        };
        let Kind::Text(text) = &dom.nodes[text_index].kind else {
            return Err("source marker not followed by exact text".into());
        };
        units.push(text.clone());
    }
    Ok(units)
}

fn durable<'a>(document: &str, units: &'a [Value], source: &[String]) -> Result<Vec<&'a Value>> {
    if document.is_empty() {
        return Err("missing canonical document ID".into());
    }
    let mut selected = units
        .iter()
        .filter(|unit| unit["translation_order"].as_i64().is_some())
        .collect::<Vec<_>>();
    selected.sort_by_key(|unit| unit["translation_order"].as_i64());
    if source.len() != selected.len() {
        return Err("batch provenance does not cover every source unit".into());
    }
    let mut ids = std::collections::HashSet::new();
    for (text, unit) in source.iter().zip(&selected) {
        let unit_id = unit["source_unit_id"]
            .as_str()
            .filter(|s| !s.is_empty())
            .ok_or("missing source unit ID")?;
        if !ids.insert(unit_id)
            || unit["source_text"] != text.as_str()
            || unit["source_text_hash"] != sha(text)
            || unit.get("document_id").is_some_and(|id| id != document)
            || !unit_id.starts_with(&format!("{document}:"))
        {
            return Err("INTERNAL_SCOPE_MISMATCH: batch canonical source unit".into());
        }
    }
    Ok(selected)
}

struct Target {
    text: String,
    path: String,
}

fn targets(marked: &str, count: usize) -> Result<Vec<Vec<Target>>> {
    let dom = Fragment::parse(marked, true);
    let root = dom.root();
    let mut slots = visible_slots(&dom, root)
        .into_iter()
        .map(|s| (s.id, s))
        .collect::<HashMap<_, _>>();
    let mut grouped = (0..count).map(|_| Vec::new()).collect::<Vec<_>>();
    let mut current = None;
    let mut next = 0usize;
    for index in dom.order(root) {
        if let Some(marker) = id(&dom.nodes[index].kind) {
            if marker != next || marker >= count {
                return Err("ambiguous target DOM marker order".into());
            }
            next += 1;
            current = Some(marker);
            continue;
        }
        if let (Some(unit), Some(slot)) = (current, slots.remove(&index)) {
            let (prefix, _) = slot
                .path
                .rsplit_once("/text()[")
                .ok_or("invalid target DOM slot")?;
            grouped[unit].push(Target {
                text: trim(&slot.text).to_owned(),
                path: format!("{prefix}/text()[{}]", slot.ordinal),
            });
        }
    }
    if next != count || grouped.iter().any(Vec::is_empty) {
        return Err("batch provenance has missing target fragments".into());
    }
    Ok(grouped)
}

fn edges(unit: &Value, targets: &[Target], index: usize, repair: &Value) -> Vec<Value> {
    let split = targets.len() > 1;
    let source = unit["source_text"].as_str().expect("checked source text");
    let hash = sha(source);
    targets.iter().enumerate().map(|(part, target)| {
        let slot = if split { format!("TGT_{index:06}_{part:03}") } else { format!("TGT_{index:06}") };
        json!({"source_unit_id":unit["source_unit_id"],"target_slot_id":slot,
            "target_fragment_id":format!("TFR_{index:06}_{part:03}"),
            "source_text":source,"translated_text":target.text,
            "alignment_kind":if split {"SPLIT"} else if repair["changed"] == true {"MARKER_RENUMBERED"} else {"EXACT"},
            "origin":"translation","source_hash_short":&hash[..12],"target_dom_path":target.path,
            "part_index":part,"part_count":targets.len(),"marker_repair":repair})
    }).collect()
}

/// Rebuild from source-owned TSEG text and actual durable canonical units.
/// No positional guessing or invented source IDs. Empty provenance is allowed
/// only if the canonical source has no translatable units.
pub fn build_provenance(
    marked_source: &str,
    marked_target: &str,
    document: &str,
    units: &[Value],
) -> Result<Vec<Value>> {
    let exact = exact_source(marked_source)?;
    let selected = durable(document, units, &exact)?;
    if selected.is_empty() {
        return Ok(Vec::new());
    }
    let (canonical, repair) = canonicalize(marked_source, marked_target)?;
    let groups = targets(&canonical, selected.len())?;
    Ok(selected
        .into_iter()
        .zip(groups)
        .enumerate()
        .flat_map(|(index, (unit, group))| edges(unit, &group, index, &repair))
        .collect())
}

fn clean_artifacts(raw: &str) -> String {
    static RE: OnceLock<Regex> = OnceLock::new();
    let pattern = RE.get_or_init(|| Regex::new(r"[—–]\s*>\s*[—–]").unwrap());
    let mut dom = Fragment::new(raw);
    let mut changed = false;
    for index in dom.order(0) {
        if dom
            .parent_named(index, |n| matches!(n, "script" | "style" | "pre" | "code"))
            .is_some()
        {
            continue;
        }
        let Kind::Text(text) = &mut dom.nodes[index].kind else {
            continue;
        };
        if pattern.is_match(text) {
            *text = pattern.replace_all(text, "–").into_owned();
            changed = true;
        }
    }
    if changed {
        dom.html()
    } else {
        raw.to_owned()
    }
}

/// Repeat the full-document completeness gate after media and shell restore.
/// Produce the exact file candidate without service markers; no I/O here.
pub fn finalize_marked(
    source: &str,
    path: &str,
    marked_source: &str,
    marked_target: &str,
) -> Result<String> {
    let (ok, reason) = validate_completeness(marked_source, marked_target);
    if !ok {
        return Err(reason.into());
    }
    let stripped = publication_gate::strip_markers(marked_target);
    publication_gate::finalize(source, &clean_artifacts(&stripped), path)
}
