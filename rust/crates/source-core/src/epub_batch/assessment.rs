//! Validate each candidate independently, before the project-context gate.
use super::{completeness::validate_completeness, qa::cjk_only};
use crate::{
    book_text::Result,
    translation_render::{prepare_media, restore_media},
};
use serde_json::{json, Value};

mod document;
mod normalization;
mod paragraphs;
mod structure;

pub use document::{restore_document, restore_documents};
pub use structure::validate_structure;

/// Structure, completeness, then terminology, media and document assembly.
/// A candidate is never an authorization to publish or complete a task.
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
    let source_hash = chapter["source_hash"]
        .as_str()
        .ok_or("missing source identity")?;
    let Some(body) = body else {
        return Ok(
            json!({"path":path,"source_hash":source_hash,"candidate_html":null,
            "structure":{"ok":false,"reason":"Маркеры не найдены или пустой контент"},
            "completeness":{"ok":false,"reason":"Маркеры не найдены или пустой контент"},
            "validated_body":null,"restored_body":null,"cjk_findings":[]}),
        );
    };
    let cleaned = chapter["cleaned_body"]
        .as_str()
        .ok_or("missing cleaned source body")?;
    let source_media = prepare_media(cleaned, false);
    let source = source_media["content_with_placeholders"]
        .as_str()
        .ok_or("missing source placeholders")?;
    let (structural, structural_reason, validated) = validate_structure(source, &body);
    let (complete, reason) = validate_completeness(marked, &validated);
    let cjk = cjk_only(&validated);
    let restored = (structural && complete).then(|| restore_media(&validated, &chapter["media"]));
    Ok(
        json!({"path":path,"source_hash":source_hash,"candidate_html":body,
        "structure":{"ok":structural,"reason":structural_reason},
        "completeness":{"ok":complete,"reason":reason},"validated_body":validated,
        "restored_body":restored,"cjk_findings":cjk}),
    )
}

#[cfg(test)]
mod tests {
    use super::{restore_document, restore_documents, validate_structure};
    use serde_json::json;

    #[test]
    fn original_shell_and_local_failures_are_preserved() {
        let source = "<?xml version=\"1.0\"?><html xmlns=\"http://www.w3.org/1999/xhtml\"><head><title>原文</title><link href=\"style.css\"/></head><!-- <body>fake</body> --><body class=\"old\"><p>原文</p></body></html>";
        let body = "<body class=\"new\"><p>Перевод</p></body>";
        let restored = restore_document(source, body).unwrap();
        assert!(restored.starts_with("<?xml version=\"1.0\"?>"));
        assert!(restored.contains("<head><title>原文</title><link href=\"style.css\"/></head>"));
        assert!(restored.contains("<!-- <body>fake</body> -->"));
        assert!(restored.contains(body));
        assert!(restore_document(source, "<p>Перевод</p>").is_err());
        assert_eq!(restore_document("<p>原文</p>", body).unwrap(), body);

        let chapters = [("a.xhtml".to_owned(), source.to_owned())];
        let mut candidates = [json!({"path":"a.xhtml","source_hash":"wrong",
            "structure":{"ok":true},"completeness":{"ok":true},
            "terminology":{"status":"CHECKED"},"restored_body":body})];
        assert!(restore_documents(&chapters, &mut candidates).is_err());
    }

    #[test]
    fn paragraph_repair_is_bounded_and_structure_is_independent() {
        let (valid, _, repaired) =
            validate_structure("<body><p>原文</p></body>", "<body><p>Перевод</body>");
        assert!(valid);
        assert_eq!(repaired, "<body><p>Перевод</p></body>");
        assert!(!validate_structure("<body><h2>原文</h2></body>", "<body><p>Перевод</p></body>").0);
        assert!(
            !validate_structure(
                "<body><p><a href='x'>原文</a></p></body>",
                "<body><p>Перевод</p></body>"
            )
            .0
        );
    }
}
