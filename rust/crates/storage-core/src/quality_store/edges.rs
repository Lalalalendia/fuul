//! Original complete source coverage and many-to-many alignment contract.
use super::base::{canonical, default, field, query, required, QualityStore};
use crate::Result;
use rusqlite::{params, Connection};
use serde_json::{json, Value};
use std::collections::{BTreeMap, HashMap, HashSet};

struct Edge<'a> {
    source: &'a str,
    fragment: &'a str,
    slot: &'a str,
    text: &'a str,
    item: &'a Value,
    hash: &'a str,
    part: i64,
}

fn translatable(conn: &Connection, document: &str) -> Result<Vec<Value>> {
    query(
        conn,
        "SELECT * FROM source_units WHERE document_id=? AND translation_order IS NOT NULL
         ORDER BY translation_order,unit_index",
        [document],
    )
}

#[derive(Default)]
struct Seen<'a> {
    edges: HashSet<(&'a str, &'a str)>,
    fragments: HashMap<&'a str, (&'a str, &'a str)>,
    slots: HashMap<&'a str, (&'a str, &'a str)>,
}

impl<'a> Seen<'a> {
    fn add(&mut self, edge: &Edge<'a>) -> Result<()> {
        if !self.edges.insert((edge.source, edge.fragment)) {
            return Err("duplicate translation alignment edge".into());
        }
        let fragment = (edge.slot, edge.text);
        let slot = (edge.fragment, edge.text);
        if self
            .fragments
            .insert(edge.fragment, fragment)
            .is_some_and(|old| old != fragment)
            || self
                .slots
                .insert(edge.slot, slot)
                .is_some_and(|old| old != slot)
        {
            return Err("contradictory translation fragment/slot".into());
        }
        Ok(())
    }
}

fn prepare<'a>(units: &'a [Value], items: &'a [Value]) -> Result<Vec<Edge<'a>>> {
    let by_id: HashMap<_, _> = units
        .iter()
        .map(|unit| (field(unit, "source_unit_id"), unit))
        .collect();
    let mut edges = Vec::new();
    let mut seen = Seen::default();
    let mut covered = HashSet::new();
    for (index, item) in items.iter().enumerate() {
        let source = required(item, "source_unit_id")?;
        let unit = by_id
            .get(source)
            .ok_or("foreign or nontranslatable source unit")?;
        let slot = required(item, "target_slot_id")?;
        let fragment = default(item, "target_fragment_id", slot);
        let text = required(item, "translated_text")?;
        if item["source_text"] != unit["source_text"] || text.trim().is_empty() {
            return Err("provenance immutable source mismatch or empty target".into());
        }
        let source_hash = required(unit, "source_text_hash")?;
        let short = source_hash.get(..12).ok_or("invalid source unit hash")?;
        let edge = Edge {
            source,
            fragment,
            slot,
            text,
            item,
            hash: default(item, "source_hash_short", short),
            part: item["part_index"].as_i64().unwrap_or(i64::try_from(index)?),
        };
        seen.add(&edge)?;
        covered.insert(source);
        edges.push(edge);
    }
    if covered.len() != units.len() {
        return Err("incomplete translation provenance".into());
    }
    Ok(edges)
}

fn marker() -> Value {
    json!({"kind":"exact","changed":false,"runs":[]})
}

fn metadata(item: &Value) -> String {
    let repair = item
        .get("marker_repair")
        .filter(|value| !value.is_null())
        .cloned()
        .unwrap_or_else(marker);
    canonical(
        &json!({"part_count":item["part_count"].as_i64().unwrap_or(1),"marker_repair":repair}),
    )
}

fn insert_edges(conn: &Connection, revision: i64, edges: &[Edge<'_>], now: f64) -> Result<()> {
    let mut insert = conn.prepare(
        "INSERT INTO translation_alignment_edges
         (revision_id,source_unit_id,target_fragment_id,target_slot_id,translated_text,
          alignment_kind,origin,source_hash_short,target_dom_path,part_index,metadata_json,created_at)
         VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
    )?;
    for edge in edges {
        insert.execute(params![
            revision,
            edge.source,
            edge.fragment,
            edge.slot,
            edge.text,
            default(edge.item, "alignment_kind", "EXACT"),
            default(edge.item, "origin", "translation"),
            edge.hash,
            field(edge.item, "target_dom_path"),
            edge.part,
            metadata(edge.item),
            now
        ])?;
    }
    Ok(())
}

fn insert_legacy(
    conn: &Connection,
    revision: i64,
    units: &[Value],
    edges: &[Edge<'_>],
    now: f64,
) -> Result<()> {
    let mut grouped: BTreeMap<&str, Vec<&Edge<'_>>> = BTreeMap::new();
    for edge in edges {
        grouped.entry(edge.source).or_default().push(edge);
    }
    let mut used_slots = HashSet::new();
    let mut insert = conn.prepare(
        "INSERT INTO translation_provenance(revision_id,source_unit_id,target_slot_id,translated_text,created_at)
         VALUES (?,?,?,?,?)",
    )?;
    for (index, unit) in units.iter().enumerate() {
        let source = required(unit, "source_unit_id")?;
        let mut group = grouped.remove(source).ok_or("missing legacy provenance")?;
        group.sort_by_key(|edge| (edge.part, edge.fragment));
        let preferred = group[0].slot;
        let slot = if used_slots.contains(preferred) {
            format!("TGT_LEGACY_{index:06}")
        } else {
            preferred.to_owned()
        };
        if !used_slots.insert(slot.clone()) {
            return Err("legacy target slot collision".into());
        }
        let mut seen = HashSet::new();
        let text = group
            .iter()
            .map(|edge| edge.text.trim())
            .filter(|text| seen.insert(*text))
            .collect::<Vec<_>>()
            .join(" ");
        insert.execute(params![revision, source, slot, text, now])?;
    }
    Ok(())
}

pub(super) fn replace(
    conn: &Connection,
    revision: i64,
    document: &str,
    items: &[Value],
    now: f64,
) -> Result<()> {
    let units = translatable(conn, document)?;
    let edges = prepare(&units, items)?;
    conn.execute(
        "DELETE FROM translation_alignment_edges WHERE revision_id=?",
        [revision],
    )?;
    conn.execute(
        "DELETE FROM translation_provenance WHERE revision_id=?",
        [revision],
    )?;
    insert_edges(conn, revision, &edges, now)?;
    insert_legacy(conn, revision, &units, &edges, now)
}

impl QualityStore {
    pub fn validate_provenance(&self, document: &str, items: &[Value]) -> Result<()> {
        if !items.is_empty() {
            let units = translatable(&self.conn, document)?;
            prepare(&units, items)?;
        }
        Ok(())
    }

    pub fn provenance(&self, revision: i64) -> Result<Vec<Value>> {
        read_provenance(&self.conn, revision)
    }
}

pub(super) fn read_provenance(conn: &Connection, revision: i64) -> Result<Vec<Value>> {
    let mut rows = query(conn,
        "SELECT e.revision_id,e.source_unit_id,e.target_fragment_id,e.target_slot_id,
         e.translated_text,e.alignment_kind,e.origin,e.source_hash_short,e.target_dom_path,
         e.part_index,e.metadata_json,u.source_text,u.unit_index,u.raw_unit_id,u.translation_order,
         u.dom_path AS source_dom_path,u.unit_kind,u.classification_reason,u.classification_confidence
         FROM translation_alignment_edges e JOIN source_units u ON u.source_unit_id=e.source_unit_id
         WHERE e.revision_id=? ORDER BY u.unit_index,e.part_index,e.alignment_id",
        [revision])?;
    if rows.is_empty() {
        rows = query(conn,
            "SELECT p.revision_id,p.source_unit_id,p.target_slot_id AS target_fragment_id,p.target_slot_id,
             p.translated_text,'LEGACY' AS alignment_kind,'legacy' AS origin,
             substr(u.source_text_hash,1,12) AS source_hash_short,'' AS target_dom_path,
             0 AS part_index,NULL AS metadata_json,u.source_text,u.unit_index,u.raw_unit_id,
             u.translation_order,u.dom_path AS source_dom_path,u.unit_kind,u.classification_reason,
             u.classification_confidence FROM translation_provenance p
             JOIN source_units u ON u.source_unit_id=p.source_unit_id
             WHERE p.revision_id=? ORDER BY u.unit_index",
            [revision])?;
    }
    for item in &mut rows {
        let raw = item
            .as_object_mut()
            .ok_or("invalid provenance row")?
            .remove("metadata_json");
        let metadata: Value = match raw.as_ref().and_then(Value::as_str) {
            Some(text) if !text.is_empty() => serde_json::from_str(text)?,
            _ => json!({}),
        };
        item["part_count"] = json!(metadata["part_count"].as_i64().unwrap_or(1));
        item["marker_repair"] = metadata
            .get("marker_repair")
            .filter(|value| !value.is_null())
            .cloned()
            .unwrap_or_else(marker);
    }
    Ok(rows)
}

pub(super) fn validate_audit_units(units: &[Value], items: &[Value]) -> Result<()> {
    let translatable = units
        .iter()
        .filter(|unit| !unit["translation_order"].is_null())
        .cloned()
        .collect::<Vec<_>>();
    if translatable.is_empty()
        || items.is_empty()
        || items.iter().any(|edge| edge["alignment_kind"] == "LEGACY")
    {
        return Err("unverified alignment".into());
    }
    prepare(&translatable, items)?;
    Ok(())
}
