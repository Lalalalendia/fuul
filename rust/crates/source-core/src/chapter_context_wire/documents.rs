//! Reuse immutable prepared source, not a second HTML text extractor.
use crate::{
    book_text::Result,
    chapter_context::{field, list, path, predecessor},
    source_snapshot,
};
use serde_json::{json, Value};
use std::collections::HashSet;

pub fn documents(chapters: &[(String, String)], upstream: &Value) -> Result<Vec<Value>> {
    let mut seen = HashSet::new();
    chapters
        .iter()
        .enumerate()
        .map(|(index, (chapter, raw))| {
            let chapter = path(chapter);
            if chapter.is_empty() || !seen.insert(chapter.clone()) {
                return Err("duplicate or empty context chapter".into());
            }
            let prepared = source_snapshot::prepare_source(raw, "", &chapter, None);
            let text = list(&prepared["visible_text_nodes"])
                .iter()
                .filter_map(Value::as_str)
                .collect::<Vec<_>>()
                .join("\n");
            Ok(json!({"id":format!("c{index}"),"chapter_path":chapter,
                "source_hash":prepared["source_hash"],"text":text,
                "predecessor":predecessor(&upstream[&chapter])}))
        })
        .collect()
}

/// Only the predecessor of the first pending document is an anchor.
/// A cached chapter can serve as source continuity but is never requested again.
pub fn predecessor_anchor(all: &[Value], pending: &[Value], configured: &Value) -> Value {
    let Some(first) = pending.first() else {
        return json!({});
    };
    let dependency = predecessor(&first["predecessor"]);
    let chapter = field(&dependency, "chapter_path");
    if chapter.is_empty() {
        return json!({});
    }
    let mut source = all
        .iter()
        .find(|doc| doc["chapter_path"] == chapter)
        .map(|doc| field(doc, "text"))
        .unwrap_or_default();
    if source.is_empty() && path(&field(configured, "chapter_path")) == chapter {
        source = field(configured, "source");
    }
    json!({"chapter_path":chapter,"source":source,
        "translation_tail":dependency["translation_tail"]})
}
