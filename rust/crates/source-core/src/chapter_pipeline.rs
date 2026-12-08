//! Connected single-chapter offline execution boundary. The original source
//! owns identity and DOM. Provider responses are untrusted recorded input.
//! No external calls, database side effects, or permission to auto-publish.
use crate::{
    book_text::Result,
    chapter_context::{field, list, sha},
    publication_gate, quality, source_snapshot, translation_atoms, translation_coverage,
    translation_render,
};
use serde_json::{json, Value};
/// Mirrors preparation order: source-policy cleanup, TSEG/TSRC, placeholders,
/// atoms, render domains, groups. Caller retains the original HTML.
pub fn prepare(source: &str, path: &str, job: &str) -> Result<Value> {
    if job.is_empty() {
        return Err("job identity required".into());
    }
    let (cleaned, _) = source_snapshot::strip_noise(source, path, "", "");
    let (marked, units) = source_snapshot::provider_bundle(&cleaned);
    let prepared = translation_render::prepare_media(&marked, false);
    let atoms = translation_atoms::atoms(&units, job, path, None)?;
    let groups = translation_atoms::groups(&atoms, 8, 1400);
    let payload = translation_atoms::serialize(&atoms, &groups, false)?;
    Ok(
        json!({"source_hash":sha(source),"chapter_path":path,"job_id":job,"cleaned_source":cleaned,"marked_source_html":marked,"provider_units":units,"prepared":prepared,"atoms":atoms,"groups":groups,"source_atoms_json":payload}),
    )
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
    let render = translation_render::render(
        &field(&prepared["prepared"], "content_with_placeholders"),
        &coverage.json(),
    )?;
    let mut debts = translation_coverage::missing_debts(&coverage)?;
    debts.extend_from_slice(list(&render["debts"]));
    let cp = translation_coverage::checkpoint(&coverage);
    let Some(html) = render["rendered_html"]
        .as_str()
        .filter(|_| debts.is_empty())
    else {
        return Ok(
            json!({"status":"NEEDS_REPAIR","checkpoint":cp,"debts":debts,"coverage":coverage.json(),"html":null}),
        );
    };
    let restored = translation_render::restore_media(html, &prepared["prepared"]);
    let final_html = publication_gate::finalize(source, &restored, path)?;
    let target = source_snapshot::prepare_target(&final_html);
    let body = field(&target, "combined_text");
    let title = crate::publish_text::snapshot_dom(&final_html).0;
    let qc = quality::chapter(&json!({"title":title,"body":body,"chapter_no":chapter_no}))?;
    let qc = quality::attach(
        &qc,
        &quality::fingerprint(&body, &quality::glossary_revision(glossary), 1),
    );
    let provenance = translation_coverage::provenance(&coverage, document, None)?;
    Ok(
        json!({"status":"READY_FOR_REVIEW","checkpoint":cp,"debts":[],"coverage":coverage.json(),"html":final_html,"title":title,"body":body,"qc":qc,"provenance":provenance}),
    )
}
