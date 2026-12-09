//! Bilingual audit payload: stable alignment graph preferred over DOM fallback.
use crate::{
    book_text::{trim, Result},
    chapter_context::{list, sha, truthy},
    source_snapshot,
};
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};

fn required<'a>(v: &'a Value, key: &str) -> Result<&'a str> {
    v[key]
        .as_str()
        .filter(|s| !s.is_empty())
        .ok_or_else(|| format!("missing {key}").into())
}

#[derive(Default)]
struct Graph<'a> {
    by_source: HashMap<&'a str, Vec<&'a Value>>,
    targets: HashMap<&'a str, (&'a str, &'a str)>,
    fragments: HashMap<&'a str, (&'a str, &'a str)>,
    seen: HashSet<(&'a str, &'a str)>,
    ordered: Vec<Value>,
}

impl<'a> Graph<'a> {
    fn add(&mut self, item: &'a Value, sources: &HashMap<&str, &Value>) -> Result<()> {
        let source = required(item, "source_unit_id")?;
        let slot = required(item, "target_slot_id")?;
        let fragment = if truthy(&item["target_fragment_id"]) {
            required(item, "target_fragment_id")?
        } else {
            slot
        };
        let text = required(item, "translated_text")?;
        let unit = sources.get(source).ok_or("foreign source unit")?;
        if item["source_text"] != unit["source_text"] || trim(text).is_empty() {
            return Err("unproven exact source/target text".into());
        }
        if !self.seen.insert((source, fragment)) {
            return Err("duplicate alignment edge".into());
        }
        if self
            .fragments
            .insert(fragment, (slot, text))
            .is_some_and(|old| old != (slot, text))
        {
            return Err("contradictory fragment slot/text".into());
        }
        match self.targets.insert(slot, (fragment, text)) {
            Some(old) if old != (fragment, text) => return Err("contradictory target slot".into()),
            None => self
                .ordered
                .push(json!({"target_slot_id":slot,"text":text})),
            _ => {}
        }
        self.by_source.entry(source).or_default().push(item);
        Ok(())
    }

    fn unit(&self, unit: &Value) -> Result<Value> {
        let id = required(unit, "source_unit_id")?;
        let edges = self.by_source.get(id).ok_or("incomplete provenance")?;
        let mut slots = Vec::new();
        let mut fragments = Vec::new();
        for edge in edges {
            let slot = required(edge, "target_slot_id")?;
            if !slots.contains(&slot) {
                slots.push(slot);
            }
            fragments.push(if truthy(&edge["target_fragment_id"]) {
                required(edge, "target_fragment_id")?
            } else {
                slot
            });
        }
        let mut row = json!({"source_unit_id":id,"target_slot_id":slots[0],"source_text":unit["source_text"],
            "target_fragment_ids":fragments});
        if slots.len() > 1 {
            row["target_slot_ids"] = json!(slots);
        }
        Ok(row)
    }
}

fn stable(units: &[Value], provenance: &[Value]) -> Result<(Vec<Value>, Vec<Value>)> {
    let mut by_id = HashMap::new();
    for unit in units {
        if by_id
            .insert(required(unit, "source_unit_id")?, unit)
            .is_some()
        {
            return Err("duplicate canonical source unit".into());
        }
    }
    let mut graph = Graph::default();
    for edge in provenance {
        graph.add(edge, &by_id)?;
    }
    let paired = units
        .iter()
        .map(|u| graph.unit(u))
        .collect::<Result<Vec<_>>>()?;
    Ok((paired, graph.ordered))
}

fn fallback(units: &[Value], translated: &str) -> (Vec<Value>, Vec<Value>) {
    let target = source_snapshot::prepare_target(translated);
    let slots = list(&target["target_slots"]).to_vec();
    let mut node_indexes = HashMap::new();
    let mut paired = Vec::new();
    for unit in units {
        let next = node_indexes.len();
        let node = unit["text_node_index"].as_i64().unwrap_or(0);
        let index = *node_indexes.entry(node).or_insert(next);
        if index < slots.len() {
            paired.push(json!({"source_unit_id":unit["source_unit_id"],
                "source_text":unit["source_text"],"target_slot_id":format!("TGT_{index:06}")}));
        }
    }
    (paired, slots)
}

pub fn build_payload(
    source: &str,
    translated: &str,
    document: &str,
    provenance: &[Value],
    authority: &Value,
) -> Result<Value> {
    let id = if document.is_empty() {
        format!("audit:{}", sha(source))
    } else {
        document.to_owned()
    };
    let prepared = source_snapshot::prepare_source(source, &id, "", None);
    let units = list(&prepared["translatable_source_units"]);
    assemble(units, translated, provenance, authority)
}

/// Build against the immutable SQLite source-unit sequence rather than
/// regenerating canonical IDs or changing source classification.
pub fn build_payload_from_units(
    units: &[Value],
    translated: &str,
    provenance: &[Value],
    authority: &Value,
) -> Result<Value> {
    let mut selected = units
        .iter()
        .filter(|u| u["translation_order"].as_i64().is_some())
        .cloned()
        .collect::<Vec<_>>();
    selected.sort_by_key(|u| u["translation_order"].as_i64());
    assemble(&selected, translated, provenance, authority)
}

fn assemble(
    units: &[Value],
    translated: &str,
    provenance: &[Value],
    authority: &Value,
) -> Result<Value> {
    let (source_units, target_slots) = if provenance.is_empty() {
        fallback(units, translated)
    } else {
        stable(units, provenance)?
    };
    Ok(
        json!({"source_units":source_units,"target_slots":target_slots,
        "authority":if truthy(authority) {authority.clone()} else {json!({"status":"NO_CANONICAL_BINDINGS","required":[]})},
        "provenance":if provenance.is_empty() {"dom_fallback"} else {"stable"}}),
    )
}
