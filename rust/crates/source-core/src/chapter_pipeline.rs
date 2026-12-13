//! Connected single-chapter offline execution boundary. The original source
//! owns identity and DOM. Provider responses are untrusted recorded input.
//! No external calls, database side effects, or permission to auto-publish.
use crate::{
    book_text::Result,
    chapter_context::{field, list, sha},
    chapter_postprocess::finalize_target,
    primary_debts, source_snapshot, translation_atoms, translation_coverage, translation_render,
};
use serde_json::{json, Value};
/// Mirrors preparation order: source-policy cleanup, TSEG/TSRC, placeholders,
/// atoms, render domains, groups. Caller retains the original HTML.
pub fn prepare(source: &str, path: &str, job: &str) -> Result<Value> {
    prepare_scope(source, path, job, false)
}

/// Native owned primary execution has a canonical body-only source ledger.
/// The legacy offline API above retains its original full-document scope.
pub fn prepare_owned(source: &str, path: &str, job: &str) -> Result<Value> {
    prepare_scope(source, path, job, true)
}

pub fn owned_body_scope(checkpoint: &Value) -> Result<bool> {
    match checkpoint.get("source_scope") {
        None => Ok(false),
        Some(value) if value == "canonical_body_v1" => Ok(true),
        _ => Err("unknown chapter checkpoint source scope".into()),
    }
}

fn prepare_scope(source: &str, path: &str, job: &str, body_only: bool) -> Result<Value> {
    if job.is_empty() {
        return Err("job identity required".into());
    }
    let (cleaned, _) = source_snapshot::strip_noise(source, path, "", "");
    let (marked, units) = if body_only {
        source_snapshot::provider_body_bundle(&cleaned)
    } else {
        source_snapshot::provider_bundle(&cleaned)
    };
    let prepared = translation_render::prepare_media(&marked, false);
    let atoms = translation_atoms::atoms(&units, job, path, None)?;
    let groups = translation_atoms::groups(&atoms, 8, 1400);
    let payload = translation_atoms::serialize(&atoms, &groups, false)?;
    let mut result = json!({"source_hash":sha(source),"chapter_path":path,"job_id":job,"cleaned_source":cleaned,"marked_source_html":marked,"provider_units":units,"prepared":prepared,"atoms":atoms,"groups":groups,"source_atoms_json":payload});
    if body_only {
        result["source_scope"] = json!("canonical_body_v1");
    }
    Ok(result)
}
/// Rebuild immutable scope from original on resume. A pending debt can never
/// return final HTML. A finished chapter returns QC, not remote publication.
pub fn finish(
    source: &str,
    path: &str,
    job: &str,
    expected_hash: &str,
    raw_response: &str,
    checkpoint: Option<&Value>,
    repairs: &[Value],
    chapter_no: i64,
    document: &str,
    glossary: &[Value],
) -> Result<Value> {
    if expected_hash != sha(source) {
        return Err("INTERNAL_SCOPE_MISMATCH: original changed after prepare".into());
    }
    let prepared = prepare(source, path, job)?;
    let atoms = list(&prepared["atoms"]);
    if atoms.is_empty() {
        return Err("empty source atoms".into());
    }
    let mut coverage = if let Some(cp) = checkpoint {
        translation_coverage::restore(cp, atoms)?
    } else {
        translation_coverage::reconcile(raw_response, atoms, job, true)?
    };
    translation_coverage::assert_scope(&coverage, atoms)?;
    if !repairs.is_empty() {
        coverage = translation_coverage::apply_repairs(&coverage, repairs);
    }
    finish_coverage(
        source, path, &prepared, coverage, chapter_no, document, glossary, false,
    )
}

/// Local resume with durable repair records. No provider call and no
/// successful output for a mismatching original or a rejected repair.
pub fn resume_deferred(
    source: &str,
    path: &str,
    expected_hash: &str,
    checkpoint: &Value,
    repairs: &[Value],
    chapter_no: i64,
    document: &str,
    glossary: &[Value],
) -> Result<Value> {
    if expected_hash != sha(source) {
        return Err("INTERNAL_SCOPE_MISMATCH: original changed after prepare".into());
    }
    let job = field(&checkpoint["coverage"], "job_id");
    if checkpoint["mode"] != "coverage_v2"
        || checkpoint["deferred_recovery"] != true
        || checkpoint["finalize_only"] != true
        || job.is_empty()
    {
        return Err("unsupported deferred coverage checkpoint".into());
    }
    if checkpoint.get("source_hash").is_some() && checkpoint["source_hash"] != expected_hash {
        return Err("INTERNAL_SCOPE_MISMATCH: checkpoint source hash".into());
    }
    let prepared = prepare_scope(source, path, &job, owned_body_scope(checkpoint)?)?;
    let atoms = list(&prepared["atoms"]);
    if atoms.is_empty() {
        return Err("empty source atoms".into());
    }
    let coverage = translation_coverage::restore(&checkpoint["coverage"], atoms)?;
    translation_coverage::assert_scope(&coverage, atoms)?;
    let coverage = translation_coverage::apply_checked_repairs(&coverage, repairs)?;
    finish_coverage(
        source, path, &prepared, coverage, chapter_no, document, glossary, true,
    )
}

/// Primary worker path with original debt detection before final QC.
pub fn finish_planned(
    source: &str,
    path: &str,
    job: &str,
    expected_hash: &str,
    checkpoint: &Value,
    chapter_no: i64,
    document: &str,
    glossary: &[Value],
) -> Result<Value> {
    finish_planned_scope(
        source,
        path,
        job,
        expected_hash,
        checkpoint,
        chapter_no,
        document,
        glossary,
        false,
    )
}

/// Use only with a persisted, explicitly versioned native primary scope.
/// Legacy callers of finish_planned remain full-document compatible.
pub fn finish_planned_scope(
    source: &str,
    path: &str,
    job: &str,
    expected_hash: &str,
    checkpoint: &Value,
    chapter_no: i64,
    document: &str,
    glossary: &[Value],
    body_only: bool,
) -> Result<Value> {
    if expected_hash != sha(source) {
        return Err("INTERNAL_SCOPE_MISMATCH: original changed after prepare".into());
    }
    let prepared = prepare_scope(source, path, job, body_only)?;
    let atoms = list(&prepared["atoms"]);
    if atoms.is_empty() {
        return Err("empty source atoms".into());
    }
    let coverage = translation_coverage::restore(checkpoint, atoms)?;
    translation_coverage::assert_scope(&coverage, atoms)?;
    finish_coverage(
        source, path, &prepared, coverage, chapter_no, document, glossary, true,
    )
}

fn finish_coverage(
    source: &str,
    path: &str,
    prepared: &Value,
    coverage: translation_coverage::Coverage,
    chapter_no: i64,
    document: &str,
    glossary: &[Value],
    planned: bool,
) -> Result<Value> {
    let render = translation_render::render(
        &field(&prepared["prepared"], "content_with_placeholders"),
        &coverage.json(),
    )?;
    let mut debts = translation_coverage::missing_debts(&coverage)?;
    debts.extend_from_slice(list(&render["debts"]));
    if planned {
        debts = primary_debts::detect_debts(&coverage.json(), &debts)?;
    }
    let cp = translation_coverage::checkpoint(&coverage);
    let Some(html) = render["rendered_html"]
        .as_str()
        .filter(|_| debts.is_empty())
    else {
        return Ok(
            json!({"status":"NEEDS_REPAIR","checkpoint":cp,"debts":debts,"coverage":coverage.json(),"html":null}),
        );
    };
    let mut target = finalize_target(
        source,
        path,
        html,
        &prepared["prepared"],
        chapter_no,
        glossary,
        owned_body_scope(prepared)?,
    )?;
    let provenance = translation_coverage::provenance(&coverage, document, None)?;
    target["status"] = json!("READY_FOR_REVIEW");
    target["checkpoint"] = cp;
    target["debts"] = json!([]);
    target["coverage"] = coverage.json();
    target["provenance"] = json!(provenance);
    Ok(target)
}

/// Bind the recovered coverage to the canonical quality-store source IDs.
/// The original Python maps ordered translatable units 1:1. Reject a
/// different count or source text instead of guessing an alignment.
pub fn bind_durable_provenance(
    result: &Value,
    document: &str,
    units: &[Value],
) -> Result<Vec<Value>> {
    let atoms = list(&result["coverage"]["atoms"]);
    let ids = canonical_source_ids(atoms, document, units)?;
    let coverage = translation_coverage::restore(&result["checkpoint"], atoms)?;
    translation_coverage::assert_scope(&coverage, atoms)?;
    if !coverage.domain_complete() {
        return Err("incomplete publication coverage".into());
    }
    translation_coverage::provenance(&coverage, document, Some(&ids))
}

/// Pre-provider and publication mapping use the same exact text and
/// ordered source-unit identity check.
pub fn canonical_source_ids(
    atoms: &[Value],
    document: &str,
    units: &[Value],
) -> Result<Vec<Value>> {
    let mut selected: Vec<_> = units
        .iter()
        .filter(|unit| unit["translation_order"].as_i64().is_some())
        .collect();
    selected.sort_by_key(|unit| unit["translation_order"].as_i64());
    if atoms.is_empty()
        || atoms.len() != selected.len()
        || atoms.iter().zip(&selected).any(|(atom, unit)| {
            atom["source_text"] != unit["source_text"]
                || field(unit, "source_unit_id").is_empty()
                || unit["document_id"] != document
        })
    {
        return Err("INTERNAL_SCOPE_MISMATCH: canonical source-unit mapping".into());
    }
    Ok(selected
        .iter()
        .map(|unit| unit["source_unit_id"].clone())
        .collect())
}

#[cfg(test)]
mod tests {
    use super::{canonical_source_ids, owned_body_scope, prepare, prepare_owned};
    use crate::source_snapshot;

    #[test]
    fn full_xhtml_owned_scope_matches_canonical_body_units() {
        let html = "<html><head><title>第一章</title></head><body><h1>第一章</h1><p>原文第一段。</p><p>原文第二段。</p></body></html>";
        let path = "OEBPS/chapters/chapter_000001.xhtml";
        let document = "canonical-document";
        let legacy = prepare(html, path, "fixture").unwrap();
        assert_eq!(legacy["atoms"].as_array().unwrap().len(), 4);
        assert!(!owned_body_scope(&legacy).unwrap());
        let prepared = prepare_owned(html, path, "fixture").unwrap();
        assert!(owned_body_scope(&prepared).unwrap());
        assert!(owned_body_scope(&serde_json::json!({"source_scope":"unknown"})).is_err());
        let atoms = prepared["atoms"].as_array().unwrap();
        let snapshot = source_snapshot::snapshot(document, html, path, "");
        // QualityStore::register_source persists the enclosing document_id
        // on every row; the standalone source snapshot keeps it at the root.
        let mut units = snapshot["source_units"].as_array().unwrap().clone();
        for unit in &mut units {
            unit["document_id"] = serde_json::json!(document);
        }
        assert_eq!(source_snapshot::provider_bundle(html).1.len(), 4);
        assert_eq!(atoms.len(), 3);
        assert_eq!(
            canonical_source_ids(atoms, document, &units).unwrap().len(),
            3
        );
        assert_eq!(atoms[0]["source_text"], "第一章");
        assert!(prepared["marked_source_html"]
            .as_str()
            .unwrap()
            .contains("<title>第一章</title>"));
    }
}
