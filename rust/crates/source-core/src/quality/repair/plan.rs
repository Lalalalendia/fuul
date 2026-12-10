//! Select only the original repairable semantic findings, in target-slot order.
use crate::{
    book_text::Result,
    chapter_context::{field, list, truthy},
    quality::semantic,
};
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};

fn number(value: &Value) -> f64 {
    match value {
        Value::Bool(v) => f64::from(u8::from(*v)),
        Value::String(s) => s.trim().parse().unwrap_or(0.0),
        _ => value.as_f64().unwrap_or(0.0),
    }
}

fn repairable(finding: &Value) -> bool {
    let evidence = &finding["evidence"];
    let uncertain = evidence["uncertain"] == true;
    let allowed = [&finding["repair_allowed"], &evidence["repair_allowed"]]
        .into_iter()
        .find(|value| !value.is_null())
        .map_or(!uncertain, truthy);
    allowed
        && (matches!(finding["severity"].as_str(), Some("high" | "critical"))
            || (finding["severity"] == "medium"
                && number(&evidence["confidence"]) >= 0.95
                && !uncertain))
}

fn finding_key(finding: &Value) -> String {
    if truthy(&finding["finding_key"]) {
        return field(finding, "finding_key");
    }
    let evidence = &finding["evidence"];
    semantic::finding_key(
        &field(finding, "source_unit_id"),
        &field(evidence, "target_slot_id"),
        &field(finding, "code"),
        &field(evidence, "source_excerpt"),
        &field(evidence, "translation_excerpt"),
    )
}

fn prompt_finding(finding: &Value) -> Value {
    let evidence = &finding["evidence"];
    json!({
        "finding_key":finding_key(finding),"code":finding["code"],"message":finding["message"],
        "source_excerpt":evidence.get("source_excerpt").cloned().unwrap_or(json!("")),
        "translation_excerpt":evidence.get("translation_excerpt").cloned().unwrap_or(json!("")),
        "evidence_basis":evidence.get("effective_evidence_basis").cloned().unwrap_or(json!("SOURCE_EXPLICIT"))
    })
}

fn sources_by_slot(payload: &Value) -> HashMap<String, Vec<&Value>> {
    let mut by_slot: HashMap<String, Vec<&Value>> = HashMap::new();
    for unit in list(&payload["source_units"]) {
        let paired = list(&unit["target_slot_ids"]);
        if paired.is_empty() {
            by_slot
                .entry(field(unit, "target_slot_id"))
                .or_default()
                .push(unit);
        } else {
            for id in paired {
                if let Some(id) = id.as_str() {
                    by_slot.entry(id.to_owned()).or_default().push(unit);
                }
            }
        }
    }
    by_slot
}

pub fn plan_from_payload(payload: &Value, audit: &Value) -> Value {
    let source_by_slot = sources_by_slot(payload);
    let slots = list(&payload["target_slots"]);
    let mut findings: HashMap<String, Vec<Value>> = HashMap::new();
    if truthy(&audit["completed"]) {
        for finding in list(&audit["findings"]).iter().filter(|f| repairable(f)) {
            findings
                .entry(field(&finding["evidence"], "target_slot_id"))
                .or_default()
                .push(prompt_finding(finding));
        }
    }
    let targets = slots.iter().enumerate().filter_map(|(index, slot)| {
        let id = field(slot, "target_slot_id");
        let issues = findings.remove(&id)?;
        Some(json!({
            "target_slot_id":id,"source_units":source_by_slot.get(&id).cloned().unwrap_or_default(),
            "current_translation":slot["text"],"findings":issues,
            "left_context":index.checked_sub(1).map_or(json!(""), |i| slots[i]["text"].clone()),
            "right_context":slots.get(index+1).map_or(json!(""), |s| s["text"].clone())
        }))
    }).collect::<Vec<_>>();
    json!({"repair_targets":targets})
}

pub fn build_plan(
    source: &str,
    translated: &str,
    audit: &Value,
    document: &str,
    provenance: &[Value],
) -> Result<Value> {
    let payload = semantic::build_payload(source, translated, document, provenance, &Value::Null)?;
    Ok(plan_from_payload(&payload, audit))
}

/// Remove only original findings explicitly resolved by the scoped verifier.
/// The caller still owns deterministic gates and final revision acceptance.
pub fn after_verification(audit: &Value, verification: &Value) -> Value {
    let resolved = list(&verification["verdicts"])
        .iter()
        .filter(|v| v["status"] == "RESOLVED")
        .filter_map(|v| v["finding_key"].as_str())
        .collect::<HashSet<_>>();
    let findings = list(&audit["findings"])
        .iter()
        .filter(|f| !resolved.contains(finding_key(f).as_str()))
        .cloned()
        .collect::<Vec<_>>();
    let mut out = audit
        .as_object()
        .cloned()
        .map_or_else(|| json!({}), Value::Object);
    out["findings"] = json!(findings);
    out["repair_verification"] = verification.clone();
    out["completed"] = json!(true);
    out["error"] = Value::Null;
    out
}
