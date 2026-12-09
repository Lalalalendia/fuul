//! Original HTML batch protocol, distinct from unit-JSON coverage jobs.
//! Boundary validation is NOT a chapter acceptance/publication gate.
use crate::{
    book_text::Result,
    chapter_context::sha,
    emergency_chunk::body_with_tags,
    source_snapshot::{provider_bundle, strip_noise},
    translation_render::prepare_media,
};
use serde_json::{json, Value};
use std::collections::HashSet;

mod boundaries;
mod prompt;

pub use boundaries::{extract, validate_sequence};
pub use prompt::build_prompt;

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
            "units":units,"provider_html":provider,"media":media}),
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

#[cfg(test)]
mod tests {
    use super::{combined, extract, prepare};
    #[test]
    fn source_markers_and_maps_are_chapter_local() {
        let chapters = vec![
            ("one.xhtml".to_owned(),"<html><head><title>标题</title></head><body><p>他走进房间。</p><img src='a.png'/></body></html>".to_owned()),
            ("two.xhtml".to_owned(),"<body><p>她打开窗户。</p><img src='b.png'/></body>".to_owned())
        ];
        let prepared = prepare(&chapters).unwrap();
        assert_eq!(prepared.len(), 2);
        for chapter in &prepared {
            assert_eq!(chapter["units"].as_array().unwrap().len(), 1);
            assert!(chapter["provider_html"]
                .as_str()
                .unwrap()
                .contains("TSEG_000000"));
        }
        assert!(!prepared[0]["provider_html"]
            .as_str()
            .unwrap()
            .contains("标题"));
        assert_ne!(
            prepared[0]["media"]["media_map"],
            prepared[1]["media"]["media_map"]
        );
        let text = combined(&prepared).unwrap();
        assert!(text.starts_with("<!-- 0 -->\n"));
        assert!(text.ends_with("\n<!-- 2 -->"));
        assert_eq!(extract(&text, 2).unwrap().len(), 2);
        assert!(prepare(&[chapters[0].clone(), chapters[0].clone()]).is_err());
    }
}
