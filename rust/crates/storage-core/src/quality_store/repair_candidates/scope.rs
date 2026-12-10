//! Recover the original repair scope only from unresolved durable findings.
use super::super::{
    base::{field, query, required},
    revisions::{read_snapshot, AuditSnapshot},
};
use crate::Result;
use fuul_source_core::quality::{repair, semantic};
use rusqlite::Connection;
use serde_json::{json, Map, Value};
use std::collections::{BTreeSet, HashSet};

#[derive(Clone, Debug, PartialEq)]
pub struct RepairDraft {
    pub(super) snapshot: AuditSnapshot,
    pub(super) rows: Vec<Value>,
    pub(super) plan: Value,
    pub(super) keys: Vec<String>,
    pub(super) slots: Vec<String>,
    pub(super) sources: Vec<String>,
}

impl RepairDraft {
    pub fn revision_id(&self) -> i64 {
        self.snapshot.revision_id()
    }

    pub fn plan(&self) -> &Value {
        &self.plan
    }
}

pub(super) fn decode(row: &Value) -> Result<Value> {
    let evidence: Value = match row["evidence_json"].as_str() {
        Some(text) if !text.is_empty() => serde_json::from_str(text)?,
        _ => json!({}),
    };
    let key = evidence["finding_key"]
        .as_str()
        .filter(|s| !s.is_empty())
        .map(str::to_owned)
        .unwrap_or_else(|| {
            semantic::finding_key(
                field(row, "source_unit_id"),
                field(&evidence, "target_slot_id"),
                field(row, "check_code"),
                field(&evidence, "source_excerpt"),
                field(&evidence, "translation_excerpt"),
            )
        });
    Ok(
        json!({"finding_id":row["finding_id"],"code":row["check_code"],"severity":row["severity"],
        "message":row["message"],"source_unit_id":row["source_unit_id"],"evidence":evidence,
        "finding_key":key,"repair_allowed":evidence.get("repair_allowed").cloned().unwrap_or(json!(true))}),
    )
}

fn sorted(values: impl IntoIterator<Item = String>) -> Vec<String> {
    values
        .into_iter()
        .collect::<BTreeSet<_>>()
        .into_iter()
        .collect()
}

fn plan_scope(plan: &Value, findings: &[Value]) -> Result<(Vec<String>, Vec<String>, Vec<String>)> {
    let targets = plan["repair_targets"]
        .as_array()
        .ok_or("missing repair targets")?;
    let mut keys = BTreeSet::new();
    let mut slots = Vec::new();
    for target in targets {
        slots.push(required(target, "target_slot_id")?.to_owned());
        for item in target["findings"]
            .as_array()
            .ok_or("missing target findings")?
        {
            if !keys.insert(required(item, "finding_key")?.to_owned()) {
                return Err("duplicate repair finding key".into());
            }
        }
    }
    let sources = sorted(
        findings
            .iter()
            .filter(|f| keys.contains(field(f, "finding_key")))
            .filter_map(|f| f["source_unit_id"].as_str())
            .map(str::to_owned),
    );
    Ok((keys.into_iter().collect(), sorted(slots), sources))
}

pub(super) fn read_draft(
    conn: &Connection,
    revision: i64,
    selected: Option<&[String]>,
) -> Result<Option<RepairDraft>> {
    let Some(snapshot) = read_snapshot(conn, revision)? else {
        return Ok(None);
    };
    if snapshot.provenance().is_empty() {
        return Err("durable repair requires stable provenance".into());
    }
    let rows = query(conn,"SELECT * FROM quality_findings WHERE revision_id=? AND resolved_at IS NULL ORDER BY finding_id",[revision])?;
    let mut findings = rows.iter().map(decode).collect::<Result<Vec<_>>>()?;
    if let Some(keys) = selected {
        findings.retain(|f| keys.iter().any(|key| f["finding_key"] == key.as_str()));
    }
    let text = required(snapshot.row(), "translated_content")?;
    let payload = semantic::build_payload_from_units(
        snapshot.units(),
        text,
        snapshot.provenance(),
        &Value::Null,
    )?;
    let plan = repair::plan_from_payload(&payload, &json!({"completed":true,"findings":findings}));
    let (keys, slots, sources) = plan_scope(&plan, &findings)?;
    if selected.is_some_and(|expected| expected != keys.as_slice()) {
        return Err("saved repair lost its exact original findings".into());
    }
    if keys.is_empty() {
        return Ok(None);
    }
    Ok(Some(RepairDraft {
        snapshot,
        rows,
        plan,
        keys,
        slots,
        sources,
    }))
}

pub(super) fn replacements(draft: &RepairDraft, edges: &[Value]) -> Result<Value> {
    let expected = draft
        .slots
        .iter()
        .map(String::as_str)
        .collect::<HashSet<_>>();
    let mut out = Map::new();
    for edge in edges {
        let slot = field(edge, "target_slot_id");
        if !expected.contains(slot) {
            continue;
        }
        let text = required(edge, "translated_text")?;
        if out.get(slot).is_some_and(|prior| prior != text) {
            return Err("contradictory candidate slot".into());
        }
        out.insert(slot.to_owned(), json!(text));
    }
    if out.len() != expected.len() {
        return Err("candidate lost target slot".into());
    }
    Ok(Value::Object(out))
}

pub(super) fn materialize(draft: &RepairDraft, changes: &Value) -> Result<(String, Vec<Value>)> {
    let map = changes.as_object().ok_or("invalid replacement map")?;
    if !map.keys().eq(draft.slots.iter()) {
        return Err("repair replacement scope mismatch".into());
    }
    let targets = draft.plan["repair_targets"]
        .as_array()
        .ok_or("missing repair targets")?;
    if targets
        .iter()
        .all(|target| changes[field(target, "target_slot_id")] == target["current_translation"])
    {
        return Err("repair changed no requested target slot".into());
    }
    let original = required(draft.snapshot.row(), "translated_content")?;
    let html = repair::apply_replacements(original, changes, draft.snapshot.provenance())?;
    if html == original {
        return Err("repair changed no document text".into());
    }
    let edges = repair::updated_provenance(draft.snapshot.provenance(), changes);
    Ok((html, edges))
}
