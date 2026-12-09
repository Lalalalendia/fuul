//! Complete a leaf from source-scoped saved coverage, not arbitrary HTML.
use super::dom::texts;
use crate::{
    book_text::Result,
    chapter_context::{field, list, sha},
    chapter_pipeline, translation_coverage,
};
use serde_json::{json, Value};

pub(super) fn complete(
    pending: &Value,
    checkpoint: &Value,
    chapter: &str,
    document: &str,
) -> Result<Value> {
    let source = field(pending, "source_html");
    let job = field(pending, "job_id");
    let ids = list(&pending["source_unit_ids"]);
    if checkpoint["job_id"] != job || ids.is_empty() || document.is_empty() {
        return Err("split leaf scope mismatch".into());
    }
    let result = chapter_pipeline::finish_planned(
        &source,
        chapter,
        &job,
        &sha(&source),
        checkpoint,
        0,
        document,
        &[],
    )?;
    if result["status"] != "READY_FOR_REVIEW" {
        return Err("split leaf still has unresolved recovery debt".into());
    }
    let atoms = list(&result["coverage"]["atoms"]);
    if ids.len() != atoms.len()
        || atoms
            .iter()
            .map(|atom| field(atom, "source_text"))
            .collect::<Vec<_>>()
            != texts(&source)
    {
        return Err("split leaf canonical source mapping changed".into());
    }
    let coverage = translation_coverage::restore(&result["checkpoint"], atoms)?;
    translation_coverage::assert_scope(&coverage, atoms)?;
    if !coverage.domain_complete() {
        return Err("split leaf incomplete coverage".into());
    }
    let provenance = translation_coverage::provenance(&coverage, document, Some(ids))?;
    let mut node = pending.clone();
    node["kind"] = json!("complete_leaf");
    node["translated_html"] = result["html"].clone();
    node["provenance"] = json!(provenance);
    node["provenance_version"] = json!(2);
    // Retained coverage permits deterministic verification after reopening
    // the checkpoint. Python ignores this additional complete-leaf field.
    node["_fuul_coverage"] = result["checkpoint"].clone();
    Ok(node)
}

pub(super) fn checked(
    node: &Value,
    checkpoint: &Value,
    chapter: &str,
) -> Result<translation_coverage::Coverage> {
    let source = field(node, "source_html");
    let job = field(node, "job_id");
    let prepared = chapter_pipeline::prepare(&source, chapter, &job)?;
    let atoms = list(&prepared["atoms"]);
    if checkpoint["job_id"] != job
        || atoms.is_empty()
        || atoms.len() != list(&node["source_unit_ids"]).len()
        || atoms
            .iter()
            .map(|atom| field(atom, "source_text"))
            .collect::<Vec<_>>()
            != texts(&source)
    {
        return Err("paid split leaf source scope mismatch".into());
    }
    let coverage = translation_coverage::restore(checkpoint, atoms)?;
    translation_coverage::assert_scope(&coverage, atoms)?;
    if translation_coverage::checkpoint(&coverage) != *checkpoint {
        return Err("noncanonical split leaf coverage checkpoint".into());
    }
    Ok(coverage)
}

pub(super) fn paid(pending: &Value, checkpoint: &Value, chapter: &str) -> Result<Value> {
    checked(pending, checkpoint, chapter)?;
    let mut node = pending.clone();
    node["kind"] = json!("paid_leaf");
    node["_fuul_coverage"] = checkpoint.clone();
    Ok(node)
}

pub(super) fn pending_shape(node: &Value) -> Result<Value> {
    let mut pending = node.clone();
    let map = pending.as_object_mut().ok_or("invalid split leaf")?;
    for key in ["_fuul_coverage", "coverage", "_fuul_applied_debts"] {
        map.remove(key);
    }
    pending["kind"] = json!("pending_leaf");
    Ok(pending)
}

pub(super) fn verify_paid(expected: &Value, stored: &Value, chapter: &str) -> Result<()> {
    if pending_shape(stored)? != *expected {
        return Err("paid leaf identity mismatch".into());
    }
    checked(expected, &stored["_fuul_coverage"], chapter)?;
    if stored["kind"] == "deferred_leaf" {
        if stored["coverage"] != stored["_fuul_coverage"]
            || !stored["_fuul_applied_debts"].as_array().is_some_and(|ids| {
                ids.iter()
                    .all(|id| id.as_str().is_some_and(|s| !s.is_empty()))
                    && ids
                        .iter()
                        .map(Value::to_string)
                        .collect::<std::collections::HashSet<_>>()
                        .len()
                        == ids.len()
            })
        {
            return Err("invalid deferred leaf evidence".into());
        }
    } else if stored.get("coverage").is_some() || stored.get("_fuul_applied_debts").is_some() {
        return Err("unexpected paid leaf metadata".into());
    }
    Ok(())
}
