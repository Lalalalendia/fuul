//! Original HTML batch protocol, distinct from unit-JSON coverage jobs.
//! Boundary validation is NOT a chapter acceptance/publication gate.
use crate::{
    book_text::Result,
    chapter_context::sha,
    emergency_chunk::body_with_tags,
    source_snapshot::{provider_bundle, strip_noise},
    translation_render::{prepare_media, restore_media},
};
use serde_json::{json, Value};
use std::collections::HashSet;

mod boundaries;
mod completeness;
mod prompt;
mod qa;

pub use boundaries::{extract, validate_sequence};
pub use completeness::validate_completeness;
pub use prompt::build_prompt;
pub use qa::{lexical_gates, lexical_probe};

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

/// Independent local assessment. A complete TSEG result is still only a
/// candidate: terminology, structural validation and provenance are pending.
pub fn assess(prepared: &[Value], bodies: Vec<Option<String>>) -> Result<Vec<Value>> {
    if prepared.len() != bodies.len() {
        return Err("batch assessment scope mismatch".into());
    }
    prepared
        .iter()
        .zip(bodies)
        .map(|(chapter, body)| assess_one(chapter, body))
        .collect()
}

fn assess_one(chapter: &Value, body: Option<String>) -> Result<Value> {
    let path = chapter["path"].as_str().ok_or("missing chapter path")?;
    let marked = chapter["marked_source"]
        .as_str()
        .ok_or("missing marked source")?;
    let Some(body) = body else {
        return Ok(
            json!({"path":path,"candidate_html":null,"completeness":{"ok":false,"reason":"Маркеры не найдены или пустой контент"},"restored_body":null,"cjk_findings":[]}),
        );
    };
    let (ok, reason) = validate_completeness(marked, &body);
    let cjk = qa::cjk_only(&body);
    let restored = ok.then(|| restore_media(&body, &chapter["media"]));
    Ok(
        json!({"path":path,"candidate_html":body,"completeness":{"ok":ok,"reason":reason},"restored_body":restored,"cjk_findings":cjk}),
    )
}

#[cfg(test)]
mod tests {
    use super::{assess, combined, extract, prepare};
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

    #[test]
    fn assessment_keeps_chapter_media_and_missing_candidates_isolated() {
        let chapters = vec![
            (
                "one.xhtml".into(),
                "<body><p>他走进房间。</p><img src='a.png'/></body>".into(),
            ),
            (
                "two.xhtml".into(),
                "<body><p>她打开窗户。</p><img src='b.png'/></body>".into(),
            ),
        ];
        let prepared = prepare(&chapters).unwrap();
        let first = prepared[0]["provider_html"]
            .as_str()
            .unwrap()
            .replace("他走进房间。", "Он вошёл в комнату.");
        let result = assess(&prepared, vec![Some(first), None]).unwrap();
        assert_eq!(result[0]["completeness"]["ok"], true);
        let html = result[0]["restored_body"].as_str().unwrap();
        assert!(html.contains("a.png"));
        assert!(!html.contains("b.png"));
        assert_eq!(result[1]["completeness"]["ok"], false);
        assert!(result[1]["restored_body"].is_null());
        assert!(assess(&prepared, vec![None]).is_err());
    }
}
