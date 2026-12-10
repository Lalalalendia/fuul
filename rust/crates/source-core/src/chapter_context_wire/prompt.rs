//! Keep the frozen Python prompt resource authoritative.
use crate::{
    book_text::{trim, Result},
    chapter_context::{field, path, predecessor},
    translation_prompt::internal_template,
};
use serde_json::{json, Value};

fn public_document(doc: &Value) -> Value {
    let mut value = json!({"id":field(doc,"id"),"chapter_path":field(doc,"chapter_path"),
        "source":field(doc,"text")});
    let dependency = predecessor(&doc["predecessor"]);
    if dependency["chapter_path"] != "" {
        value["predecessor_chapter_path"] = dependency["chapter_path"].clone();
        value["predecessor_translation_tail"] = dependency["translation_tail"].clone();
    }
    value
}

pub fn build_prompt(documents: &[Value], glossary: &str, anchor: &Value) -> Result<String> {
    let template = internal_template("chapter_context_extraction_prompt");
    if template.is_empty() {
        return Err("missing original chapter context prompt".into());
    }
    let anchor = if anchor.as_object().is_some_and(|o| !o.is_empty()) {
        json!({"chapter_path":path(&field(anchor,"chapter_path")),
            "source":field(anchor,"source"),"translation_tail":trim(&field(anchor,"translation_tail"))})
    } else {
        json!({})
    };
    let documents = documents.iter().map(public_document).collect::<Vec<_>>();
    Ok(template
        .replace("{glossary_context}", glossary)
        .replace(
            "{predecessor_anchor_json}",
            &serde_json::to_string_pretty(&anchor)?,
        )
        .replace(
            "{documents_json}",
            &serde_json::to_string_pretty(&documents)?,
        ))
}
