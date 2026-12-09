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
