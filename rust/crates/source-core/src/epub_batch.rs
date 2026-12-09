//! Original HTML batch protocol, distinct from unit-JSON coverage jobs.
//! Boundary validation is NOT a chapter acceptance/publication gate.
use crate::{book_text::Result, translation_render::restore_media};
use serde_json::{json, Value};

mod boundaries;
mod completeness;
mod context;
mod preparation;
mod prompt;
mod qa;

pub use boundaries::{extract, validate_sequence};
pub use completeness::validate_completeness;
pub use context::BatchGlossary;
pub use preparation::{combined, prepare};
pub use prompt::build_prompt;
pub use qa::{lexical_gates, lexical_probe};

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
