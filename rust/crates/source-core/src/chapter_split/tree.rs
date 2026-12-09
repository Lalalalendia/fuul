//! Original split_v2 pending/complete leaf layout with exact immutable
//! source/ID reconstruction on restore. Deferred leaf orchestration is
//! a subsequent worker boundary; this module never starts an API call.
use super::{
    dom::{balanced, merge, texts},
    leaf,
};
use crate::{
    book_text::Result,
    chapter_context::{field, list, sha},
};
use serde_json::{json, Value};
use std::collections::HashSet;

#[derive(Clone, Copy)]
pub struct PlanInput<'a> {
    /// Cleaned parent HTML used to prepare the original provider units.
    pub source: &'a str,
    pub chapter: &'a str,
    pub document: &'a str,
    pub log_prefix: &'a str,
    pub ids: &'a [Value],
    pub offset: usize,
    pub soft_target: usize,
}

fn job_id(chapter: &str, prefix: &str) -> String {
    if prefix.contains(".L1") || prefix.contains(".R1") {
        format!("leaf-{}", &sha(&format!("{chapter}|{prefix}"))[..16])
    } else {
        "j0".to_owned()
    }
}

fn leaf(input: PlanInput<'_>) -> Value {
    json!({"kind":"pending_leaf","source_html":input.source,"job_id":job_id(input.chapter,input.log_prefix),
        "log_prefix":input.log_prefix,"source_unit_ids":input.ids,"source_unit_offset":input.offset,
        "apply_prettify":false})
}

fn children(input: PlanInput<'_>, depth: usize) -> Result<Value> {
    if depth > 128 {
        return Err("split tree depth limit".into());
    }
    let units = texts(input.source);
    let Some(split) = balanced(input.source, &units, input.soft_target)? else {
        return Ok(leaf(input));
    };
    let n = texts(&split.left).len();
    let offset = input
        .offset
        .checked_add(n)
        .ok_or("split unit offset overflow")?;
    let lp = format!("{}.L1", input.log_prefix);
    let rp = format!("{}.R1", input.log_prefix);
    let left = children(
        PlanInput {
            source: &split.left,
            ids: &input.ids[..n],
            log_prefix: &lp,
            ..input
        },
        depth + 1,
    )?;
    let right = children(
        PlanInput {
            source: &split.right,
            ids: &input.ids[n..],
            log_prefix: &rp,
            offset,
            ..input
        },
        depth + 1,
    )?;
    Ok(
        json!({"kind":"branch","merge_path":split.merge_path,"left":left,"right":right,"log_prefix":input.log_prefix}),
    )
}

pub fn build(input: PlanInput<'_>) -> Result<Value> {
    if input.soft_target == 0
        || input.ids.is_empty()
        || input.document.is_empty()
        || input.log_prefix.is_empty()
        || input.chapter.is_empty()
        || texts(input.source).len() != input.ids.len()
        || input
            .ids
            .iter()
            .any(|id| id.as_str().is_none_or(str::is_empty))
        || input
            .ids
            .iter()
            .map(|id| id.as_str().unwrap())
            .collect::<HashSet<_>>()
            .len()
            != input.ids.len()
    {
        return Err("invalid canonical split input".into());
    }
    Ok(
        json!({"mode":"split_v2","schema_version":2,"tree":children(input,0)?,
        "_fuul_source_hash":sha(input.source),"_fuul_document":input.document,
        "_fuul_chapter":input.chapter,"_fuul_soft_target":input.soft_target}),
    )
}

fn verify(expected: &Value, stored: &Value, input: PlanInput<'_>) -> Result<()> {
    if expected["kind"] == "branch" {
        if stored["kind"] != "branch"
            || stored["merge_path"] != expected["merge_path"]
            || stored["log_prefix"] != expected["log_prefix"]
        {
            return Err("split branch identity mismatch".into());
        }
        verify(&expected["left"], &stored["left"], input)?;
        verify(&expected["right"], &stored["right"], input)?;
    } else if stored["kind"] == "complete_leaf" {
        let recomputed = leaf::complete(
            expected,
            &stored["_fuul_coverage"],
            input.chapter,
            input.document,
        )?;
        if recomputed != *stored {
            return Err("split completed leaf evidence mismatch".into());
        }
    } else if matches!(stored["kind"].as_str(), Some("paid_leaf" | "deferred_leaf")) {
        leaf::verify_paid(expected, stored, input.chapter)?;
    } else if expected != stored {
        return Err("split pending leaf identity mismatch".into());
    }
    Ok(())
}

/// Rebuild the original plan; reject sibling/parent scope substitution,
/// malformed paths or tampered already-completed results.
pub fn restore(input: PlanInput<'_>, checkpoint: &Value) -> Result<Value> {
    let expected = build(input)?;
    for key in [
        "mode",
        "schema_version",
        "_fuul_source_hash",
        "_fuul_document",
        "_fuul_chapter",
        "_fuul_soft_target",
    ] {
        if expected[key] != checkpoint[key] {
            return Err("split checkpoint parent identity mismatch".into());
        }
    }
    verify(&expected["tree"], &checkpoint["tree"], input)?;
    Ok(checkpoint.clone())
}

fn collect(node: &Value, out: &mut Vec<Value>) {
    if node["kind"] == "branch" {
        collect(&node["left"], out);
        collect(&node["right"], out);
    } else if node["kind"] == "pending_leaf" {
        out.push(node.clone());
    }
}

pub fn pending(input: PlanInput<'_>, checkpoint: &Value) -> Result<Vec<Value>> {
    let verified = restore(input, checkpoint)?;
    let mut out = Vec::new();
    collect(&verified["tree"], &mut out);
    Ok(out)
}

fn replace(node: &mut Value, job: &str, coverage: &Value, input: PlanInput<'_>) -> Result<bool> {
    if node["kind"] == "branch" {
        if replace(&mut node["left"], job, coverage, input)? {
            return Ok(true);
        }
        return replace(&mut node["right"], job, coverage, input);
    }
    if node["job_id"] != job {
        return Ok(false);
    }
    if node["kind"] != "pending_leaf" {
        return Err("completed split leaf is immutable".into());
    }
    *node = leaf::complete(node, coverage, input.chapter, input.document)?;
    Ok(true)
}

pub fn record(
    input: PlanInput<'_>,
    checkpoint: &Value,
    job: &str,
    coverage: &Value,
) -> Result<Value> {
    let mut verified = restore(input, checkpoint)?;
    if !replace(&mut verified["tree"], job, coverage, input)? {
        return Err("unknown split leaf".into());
    }
    Ok(verified)
}

fn assemble(node: &Value, provenance: &mut Vec<Value>) -> Result<Option<String>> {
    if node["kind"] != "branch" && node["kind"] != "complete_leaf" {
        return Ok(None);
    }
    if node["kind"] == "complete_leaf" {
        provenance.extend_from_slice(list(&node["provenance"]));
        return Ok(Some(field(node, "translated_html")));
    }
    let Some(left) = assemble(&node["left"], provenance)? else {
        return Ok(None);
    };
    let Some(right) = assemble(&node["right"], provenance)? else {
        return Ok(None);
    };
    let path: Vec<usize> = serde_json::from_value(node["merge_path"].clone())?;
    Ok(Some(merge(&left, &right, &path)?))
}

pub fn ready(input: PlanInput<'_>, checkpoint: &Value) -> Result<Option<Value>> {
    let verified = restore(input, checkpoint)?;
    let mut provenance = Vec::new();
    let Some(html) = assemble(&verified["tree"], &mut provenance)? else {
        return Ok(None);
    };
    if provenance
        .iter()
        .map(|edge| edge["source_unit_id"].clone())
        .collect::<Vec<_>>()
        != input.ids
    {
        return Err(
            "split assembled provenance does not cover original source IDs in order".into(),
        );
    }
    Ok(Some(json!({"html":html,"provenance":provenance})))
}

fn unfinished(node: &Value) -> Option<&Value> {
    match node["kind"].as_str() {
        Some("branch") => unfinished(&node["left"]).or_else(|| unfinished(&node["right"])),
        Some("complete_leaf") => None,
        _ => Some(node),
    }
}

/// One unit of work in original left-to-right order, including paid
/// results requiring local finalization and deferred leaves.
pub fn next(input: PlanInput<'_>, checkpoint: &Value) -> Result<Option<Value>> {
    let verified = restore(input, checkpoint)?;
    Ok(unfinished(&verified["tree"]).cloned())
}

fn replace_node(
    node: &mut Value,
    job: &str,
    expected: &Value,
    replacement: &Value,
) -> Result<bool> {
    if node["kind"] == "branch" {
        if replace_node(&mut node["left"], job, expected, replacement)? {
            return Ok(true);
        }
        return replace_node(&mut node["right"], job, expected, replacement);
    }
    if node["job_id"] != job {
        return Ok(false);
    }
    if node != expected {
        return Err("split leaf changed before transition".into());
    }
    *node = replacement.clone();
    Ok(true)
}

pub(super) fn transition(
    input: PlanInput<'_>,
    checkpoint: &Value,
    node: &Value,
    replacement: &Value,
) -> Result<Value> {
    let mut verified = restore(input, checkpoint)?;
    if !replace_node(
        &mut verified["tree"],
        &field(node, "job_id"),
        node,
        replacement,
    )? {
        return Err("split leaf no longer exists".into());
    }
    restore(input, &verified)
}

pub fn save_paid(input: PlanInput<'_>, checkpoint: &Value, coverage: &Value) -> Result<Value> {
    let node = next(input, checkpoint)?.ok_or("no pending split leaf")?;
    if node["kind"] != "pending_leaf" {
        return Err("split leaf already paid".into());
    }
    let paid = leaf::paid(&node, coverage, input.chapter)?;
    transition(input, checkpoint, &node, &paid)
}
