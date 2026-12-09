//! Chapter-local source preparation and combined provider payload.
use super::boundaries;
use crate::{
    book_text::Result,
    chapter_context::sha,
    emergency_chunk::body_with_tags,
    source_snapshot::{provider_bundle, strip_noise},
    translation_render::prepare_media,
};
use serde_json::{json, Value};
use std::collections::HashSet;

/// Per-chapter original cleaned body, immutable source hash, TSEG/TSRC
/// unit list, and exact media placeholder map. Do not mix chapter maps.
pub fn prepare(chapters: &[(String, String)]) -> Result<Vec<Value>> {
    if chapters.is_empty() {
        return Err("empty EPUB batch".into());
    }
    let mut seen = HashSet::new();
    let mut out = Vec::new();
    for (path, source) in chapters {
        if path.is_empty() || !seen.insert(path.replace('\\', "/")) {
            return Err("duplicate or empty batch chapter".into());
        }
        let (cleaned, _) = strip_noise(source, path, "", "");
        let body = body_with_tags(&cleaned);
        let (marked, units) = provider_bundle(body);
        let media = prepare_media(&marked, false);
        let provider = media["content_with_placeholders"]
            .as_str()
            .ok_or("missing batch media payload")?;
        if boundaries::has_marker(provider) {
            return Err("original contains reserved batch boundary marker".into());
        }
        out.push(
            json!({"path":path,"source_hash":sha(source),"marked_source":marked,
            "units":units,"provider_html":provider,"media":media,"cleaned_body":body}),
        );
    }
    Ok(out)
}

pub fn combined(prepared: &[Value]) -> Result<String> {
    if prepared.is_empty() {
        return Err("empty prepared batch".into());
    }
    let mut parts = Vec::with_capacity(prepared.len() * 2 + 1);
    for (i, chapter) in prepared.iter().enumerate() {
        let html = chapter["provider_html"]
            .as_str()
            .ok_or("missing prepared chapter HTML")?;
        if boundaries::has_marker(html) {
            return Err("reserved batch marker in chapter".into());
        }
        parts.push(format!("<!-- {i} -->"));
        parts.push(html.to_owned());
    }
    parts.push(format!("<!-- {} -->", prepared.len()));
    Ok(parts.join("\n"))
}
