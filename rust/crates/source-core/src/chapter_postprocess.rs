//! Final target materialization and review QC. No database or publication side effects.
use crate::{
    book_text::Result, chapter_context::field, publication_gate, quality, source_snapshot,
    translation_render,
};
use serde_json::{json, Value};

pub(crate) fn finalize_target(
    source: &str,
    path: &str,
    html: &str,
    prepared: &Value,
    chapter_no: i64,
    glossary: &[Value],
    body_only: bool,
) -> Result<Value> {
    let restored = translation_render::restore_media(html, prepared);
    let restored = if body_only {
        crate::html_slots::mirror_duplicate_title(source, &restored)
    } else {
        restored
    };
    let final_html = publication_gate::finalize(source, &restored, path)?;
    let target = source_snapshot::prepare_target(&final_html);
    let body = field(&target, "combined_text");
    let title = crate::html_slots::snapshot_dom(&final_html).0;
    let qc = quality::chapter(&json!({"title":title,"body":body,"chapter_no":chapter_no}))?;
    let qc = quality::attach(
        &qc,
        &quality::fingerprint(&body, &quality::glossary_revision(glossary), 1),
    );
    Ok(json!({"html":final_html,"title":title,"body":body,"qc":qc}))
}
