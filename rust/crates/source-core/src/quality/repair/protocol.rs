//! Strict response shape and scope for repair and independent verification.
use crate::{
    book_text::{trim, Result},
    chapter_context::{field, list},
    quality::semantic::clean,
};
use regex::Regex;
use serde_json::{json, Map, Value};
use std::{
    collections::{HashMap, HashSet},
    sync::OnceLock,
};

const REPAIR: &str = r#"You are a Chinese-to-Russian targeted semantic repair editor.
Repair ONLY the listed TARGET_SLOTS. Do not rewrite, summarize, polish, or reorder any other text.
For every target slot, return one replacement containing plain Russian text only, with no HTML tags.
Preserve all correct facts, names, terminology, numbers, punctuation intent, and local literary voice unless a listed finding requires changing them.
Use SOURCE_UNITS as authority. LEFT/RIGHT context is advisory only and must never be edited.
Return strict JSON only, exactly: {"repairs":[{"target_slot_id":"TGT_000000","replacement":"..."}]}
You MUST return every requested target_slot_id exactly once and no unrequested IDs.

"#;
const VERIFY: &str = r#"You are a scoped Chinese-to-Russian semantic repair verifier.
Verify ONLY whether each ORIGINAL_FINDING was fixed inside its listed repaired target slot. Do not audit the rest of the chapter and do not invent unrelated findings.
Use only SOURCE_UNITS, BEFORE_TRANSLATION, REPAIRED_TRANSLATION, and the narrow LEFT/RIGHT context supplied here. Never use external canon, fandom knowledge, another edition, or assumptions not explicit in these fields.
For every finding_key return exactly one status: RESOLVED, NOT_RESOLVED, NEW_LOCAL_REGRESSION, or UNCERTAIN. NEW_LOCAL_REGRESSION means the repair fixed or changed the original issue but introduced a new direct contradiction in the same repaired slot.
repaired_excerpt must be an exact substring of REPAIRED_TRANSLATION. For UNCERTAIN it may be empty.
Return strict JSON only, exactly: {"verdicts":[{"finding_key":"SF_...","target_slot_id":"TGT_000000","status":"RESOLVED","repaired_excerpt":"...","reason":"Краткое объяснение на русском"}]}
Return every requested finding_key exactly once and no unrequested keys.

"#;

pub fn repair_prompt(payload: &Value) -> Result<String> {
    Ok(format!(
        "{REPAIR}REPAIR_TARGETS:\n{}",
        serde_json::to_string_pretty(&payload["repair_targets"])?
    ))
}

pub fn verification_prompt(payload: &Value) -> Result<String> {
    Ok(format!(
        "{VERIFY}VERIFICATION_TARGETS:\n{}",
        serde_json::to_string_pretty(&payload["verification_targets"])?
    ))
}

pub(super) fn plain(value: &Value) -> Result<&str> {
    static RE: OnceLock<Regex> = OnceLock::new();
    let pattern = RE.get_or_init(|| Regex::new(r"<\s*/?\s*[A-Za-z!][^>]*>").unwrap());
    let text = value
        .as_str()
        .filter(|s| !trim(s).is_empty())
        .ok_or("empty replacement")?;
    if pattern.is_match(text) {
        return Err("replacement must be plain text, not HTML".into());
    }
    Ok(text)
}

pub fn parse_replacements(raw: &str, payload: &Value) -> Result<Value> {
    let parsed: Value = serde_json::from_str(&clean(raw))?;
    let rows = parsed["repairs"]
        .as_array()
        .ok_or("expected repairs array")?;
    let expected = list(&payload["repair_targets"])
        .iter()
        .filter_map(|v| v["target_slot_id"].as_str())
        .collect::<HashSet<_>>();
    let mut output = Map::new();
    for row in rows {
        let id = row["target_slot_id"]
            .as_str()
            .ok_or("missing target_slot_id")?;
        if !expected.contains(id) || output.contains_key(id) {
            return Err("unexpected or repeated repair target".into());
        }
        let text = plain(&row["replacement"])?;
        output.insert(id.to_owned(), json!(text));
    }
    if output.len() != expected.len() {
        return Err("repair did not return every target slot".into());
    }
    Ok(Value::Object(output))
}

pub fn build_verification(payload: &Value, replacements: &Value) -> Result<Value> {
    let mut targets = Vec::new();
    for repair in list(&payload["repair_targets"]) {
        let id = repair["target_slot_id"]
            .as_str()
            .ok_or("missing repair slot")?;
        let text = replacements
            .get(id)
            .filter(|v| !v.is_null())
            .ok_or("missing replacement for verify")?;
        for finding in list(&repair["findings"]) {
            targets.push(json!({
                "finding_key":finding["finding_key"],"target_slot_id":id,
                "source_units":repair.get("source_units").cloned().unwrap_or(json!([])),
                "before_translation":repair.get("current_translation").cloned().unwrap_or(json!("")),
                "repaired_translation":text,"original_finding":finding,
                "left_context":repair.get("left_context").cloned().unwrap_or(json!("")),
                "right_context":repair.get("right_context").cloned().unwrap_or(json!(""))
            }));
        }
    }
    Ok(json!({"verification_targets":targets}))
}

fn verdict(row: &Value, target: &Value) -> Result<Value> {
    if row["target_slot_id"] != target["target_slot_id"] {
        return Err("verdict references a foreign target slot".into());
    }
    let status = field(row, "status").to_uppercase();
    if !matches!(
        status.as_str(),
        "RESOLVED" | "NOT_RESOLVED" | "NEW_LOCAL_REGRESSION" | "UNCERTAIN"
    ) {
        return Err("unknown repair verdict".into());
    }
    let excerpt = row
        .get("repaired_excerpt")
        .map_or(Some(""), Value::as_str)
        .ok_or("invalid repaired excerpt")?;
    let reason = trim(row["reason"].as_str().ok_or("missing verdict reason")?);
    let repaired = target["repaired_translation"]
        .as_str()
        .ok_or("missing repaired translation")?;
    if reason.is_empty()
        || (excerpt.is_empty() && status != "UNCERTAIN")
        || !repaired.contains(excerpt)
    {
        return Err("unproven repair verdict".into());
    }
    Ok(
        json!({"finding_key":row["finding_key"],"target_slot_id":row["target_slot_id"],
        "status":status,"repaired_excerpt":excerpt,"reason":reason}),
    )
}

pub fn parse_verification(raw: &str, payload: &Value) -> Result<Value> {
    let parsed: Value = serde_json::from_str(&clean(raw))?;
    let rows = parsed["verdicts"]
        .as_array()
        .ok_or("expected verdicts array")?;
    let targets = list(&payload["verification_targets"]);
    let mut expected = HashMap::new();
    for target in targets {
        let key = target["finding_key"]
            .as_str()
            .ok_or("missing finding key")?;
        if expected.insert(key, target).is_some() {
            return Err("ambiguous verification scope".into());
        }
    }
    let mut by_key = HashMap::new();
    for row in rows {
        let key = row["finding_key"].as_str().ok_or("missing verdict key")?;
        let target = expected.get(key).ok_or("foreign verdict key")?;
        if by_key.insert(key, verdict(row, target)?).is_some() {
            return Err("duplicate verdict".into());
        }
    }
    if by_key.len() != expected.len() {
        return Err("missing required verdict".into());
    }
    let ordered = targets
        .iter()
        .map(|t| {
            by_key
                .remove(t["finding_key"].as_str().expect("checked key"))
                .expect("checked verdict")
        })
        .collect::<Vec<_>>();
    let statuses = ordered
        .iter()
        .filter_map(|v| v["status"].as_str())
        .collect::<HashSet<_>>();
    let status = if statuses.len() == 1 && statuses.contains("RESOLVED") {
        "resolved"
    } else if statuses.contains("NOT_RESOLVED") || statuses.contains("NEW_LOCAL_REGRESSION") {
        "rejected"
    } else {
        "pending"
    };
    Ok(json!({"completed":true,"status":status,"verdicts":ordered,"error":null}))
}
