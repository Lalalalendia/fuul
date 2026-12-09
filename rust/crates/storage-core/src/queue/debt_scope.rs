//! Durable source ownership, compatible with Python request_packing.
use crate::Result;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::collections::HashSet;

fn digest(bytes: &[u8]) -> String {
    format!("{:x}", Sha256::digest(bytes))
}

fn strings(value: &Value) -> Result<Vec<String>> {
    if value.is_null() {
        return Ok(Vec::new());
    }
    value
        .as_array()
        .ok_or("invalid debt source array")?
        .iter()
        .map(|item| {
            item.as_str()
                .map(str::to_owned)
                .ok_or_else(|| "invalid debt source string".into())
        })
        .collect()
}

pub(crate) fn scope_hash(
    parent: &str,
    job: &str,
    chapter: &str,
    payload: &Value,
) -> Result<String> {
    let hashes: Vec<_> = strings(&payload["source_texts"])?
        .iter()
        .map(|s| digest(s.as_bytes()))
        .collect();
    let canonical = json!({
        "atom_ids":strings(&payload["atom_ids"])?,
        "chapter_id":chapter,
        "job_id":job,
        "parent_task_id":parent,
        "source_hashes":hashes
    });
    Ok(digest(&serde_json::to_vec(&canonical)?))
}

pub(crate) fn bind(
    payload: &mut Value,
    parent: &str,
    job: &str,
    chapter: &str,
    version: i64,
) -> Result<()> {
    if !payload.is_object() {
        return Err("invalid debt payload".into());
    }
    let hash = scope_hash(parent, job, chapter, payload)?;
    payload["scope_version"] = json!(version);
    payload["scope_hash"] = json!(hash);
    Ok(())
}

pub(crate) fn checkpoint(payload: &Value, recovery: &Value) -> Result<Value> {
    let mut result = payload.clone();
    let values = result.as_array_mut().ok_or("invalid parent payload")?;
    let index = match values.first().and_then(Value::as_str) {
        Some("epub") => 3,
        Some("epub_chunk") => 8,
        _ => return Err("unsupported debt parent".into()),
    };
    values.resize_with(values.len().max(index + 1), || Value::Null);
    if !values[index].is_object() {
        values[index] = json!({});
    }
    let mut recovery = recovery.clone();
    if !recovery.is_object() {
        return Err("invalid recovery checkpoint".into());
    }
    recovery["deferred_recovery"] = json!(true);
    recovery["finalize_only"] = json!(true);
    values[index]["recovery_checkpoint"] = recovery;
    Ok(result)
}

struct Segment {
    ids: Vec<String>,
    source: Vec<String>,
    target: String,
}

impl Segment {
    fn parse(value: &Value, target_field: &str, needs_target: bool) -> Option<Self> {
        let ids = strings(&value["atom_ids"]).ok()?;
        let source = strings(&value["source_texts"]).ok()?;
        let target = value[target_field].as_str().unwrap_or("").trim().to_owned();
        if ids.is_empty()
            || ids.len() != source.len()
            || ids.iter().collect::<HashSet<_>>().len() != ids.len()
            || needs_target && target.is_empty()
        {
            return None;
        }
        Some(Self {
            ids,
            source,
            target,
        })
    }
}

fn joined_segments(
    left: Option<Segment>,
    original: Segment,
    right: Option<Segment>,
) -> Option<(Vec<String>, Vec<String>, String)> {
    let mut ids = Vec::new();
    let mut sources = Vec::new();
    let mut targets = Vec::new();
    for segment in [left, Some(original), right].into_iter().flatten() {
        ids.extend(segment.ids);
        sources.extend(segment.source);
        if !segment.target.is_empty() {
            targets.push(segment.target);
        }
    }
    if ids.iter().collect::<HashSet<_>>().len() != ids.len() {
        return None;
    }
    Some((ids, sources, targets.join("\n")))
}

pub(crate) fn expand(payload: &Value, kind: &str) -> Option<Value> {
    let flag = format!("{kind}_window_expanded");
    if payload[&flag] == true || payload["editable_window_expanded"] == true {
        return None;
    }
    let expansion = &payload[format!("{kind}_expansion")];
    let original = Segment::parse(payload, "current_translation", false)?;
    let left = Segment::parse(&expansion["left"], "target_translation", true);
    let right = Segment::parse(&expansion["right"], "target_translation", true);
    if left.is_none() && right.is_none() {
        return None;
    }
    let original_ids = original.ids.clone();
    let (ids, sources, target) = joined_segments(left, original, right)?;
    let added: Vec<_> = ids.iter().filter(|id| !original_ids.contains(id)).collect();
    let mut result = payload.clone();
    result["atom_ids"] = json!(ids);
    result["source_texts"] = json!(sources);
    result["current_translation"] = json!(target);
    for side in ["left", "right"] {
        let source = expansion[format!("outer_{side}_source_context")]
            .as_str()
            .unwrap_or("");
        let target = expansion[format!("outer_{side}_target_context")]
            .as_str()
            .unwrap_or("");
        result[format!("{side}_context")] = json!(source);
        result[format!("{side}_source_context")] = json!(source);
        result[format!("{side}_target_context")] = json!(target);
    }
    result["editable_window_expanded"] = json!(true);
    result[flag] = json!(true);
    result[format!("{kind}_window_original_atom_ids")] = json!(original_ids);
    result[format!("{kind}_window_added_atom_ids")] = json!(added);
    result[format!("{kind}_window_expansion_reason")] = json!("CONTEXT_ECHO");
    result.as_object_mut()?.remove("scope_hash");
    Some(result)
}
