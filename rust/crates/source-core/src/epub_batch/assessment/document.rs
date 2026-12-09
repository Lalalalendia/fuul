//! Restore the original document shell around a locally reviewed batch body.
use crate::{
    book_text::Result,
    chapter_context::sha,
    emergency_chunk::replace_body,
    html_dom::{name, Fragment},
};
use serde_json::{json, Value};

fn bodies(raw: &str) -> usize {
    let dom = Fragment::new(raw);
    dom.order(0)
        .iter()
        .filter(|&&id| name(&dom.nodes[id].kind) == "body")
        .count()
}

/// Keep the original XML declaration, head, namespaces and trailing bytes.
/// Reject malformed/ambiguous shells instead of serializing away metadata.
pub fn restore_document(original: &str, translated: &str) -> Result<String> {
    match bodies(original) {
        0 => Ok(translated.to_owned()),
        1 if bodies(translated) == 1 => {
            replace_body(original, translated).ok_or_else(|| "Ошибка парсинга body".into())
        }
        _ => Err("Ошибка парсинга body".into()),
    }
}

/// A reviewed marked XHTML is a candidate, not an accepted revision.
pub fn restore_documents(chapters: &[(String, String)], candidates: &mut [Value]) -> Result<()> {
    if chapters.len() != candidates.len() {
        return Err("batch document scope mismatch".into());
    }
    for ((path, source), candidate) in chapters.iter().zip(candidates) {
        if candidate["path"] != path.as_str() || candidate["source_hash"] != sha(source) {
            return Err("batch document identity mismatch".into());
        }
        let ready = candidate["structure"]["ok"] == true
            && candidate["completeness"]["ok"] == true
            && candidate["terminology"]["status"] == "CHECKED";
        if !ready {
            candidate["document"] = json!({"status":"NOT_READY"});
            continue;
        }
        let body = candidate["restored_body"]
            .as_str()
            .ok_or("missing restored body")?;
        candidate["document"] = match restore_document(source, body) {
            Ok(html) => json!({"status":"MARKED_CANDIDATE","html":html}),
            Err(error) => json!({"status":"INVALID_BODY","reason":error.to_string()}),
        };
    }
    Ok(())
}
