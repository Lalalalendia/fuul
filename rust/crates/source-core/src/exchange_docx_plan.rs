//! DOCX reimport planner; parser originals remain authoritative.
use crate::{
    book_text::{trim, Result},
    exchange_common::{document_matches, fallback, field, num, plan},
    exchange_docx::parse_docx,
    ready_translation::text_to_html,
};
use serde_json::{json, Value};
use std::{collections::HashMap, path::Path};

pub fn plan_docx(path: &Path, source: &Value, current: &[Value], edited_at: &str) -> Result<Value> {
    let doc = parse_docx(path)?;
    let kind = field(&doc, "kind");
    let same = document_matches(&doc, source);
    let lookup: HashMap<i64, &Value> = current
        .iter()
        .map(|x| (num(x, "chapter_index"), x))
        .collect();
    let mut rows = Vec::new();
    let empty = Value::Null;
    for item in doc["chapters"].as_array().unwrap() {
        let i = num(item, "chapter_index");
        let imported = field(item, "text");
        let row = lookup.get(&i).copied().unwrap_or(&empty);
        let mut base = json!({"chapter_index":i,"chapter_title":fallback(field(row,"chapter_title"),field(item,"chapter_title")),"chapter_url":field(row,"chapter_url")});
        let fields = if kind == "source" {
            let original = field(row, "source_text");
            let normalized = field(row, "normalized_source_text");
            if trim(original).is_empty() {
                return Err(
                    "DOCX-реимпорт исходников требует существующий parser-original в БД".into(),
                );
            }
            let existing = if !trim(field(row, "edited_at")).is_empty() {
                field(row, "edited_source_text")
            } else {
                ""
            };
            let baseline = fallback(existing, fallback(normalized, original));
            let edited = if !existing.is_empty() && imported == existing {
                existing
            } else if imported == baseline {
                ""
            } else {
                imported
            };
            json!({"source_text":original,"normalized_source_text":normalized,"edited_source_text":edited,"normalization_status":field(row,"normalization_status"),"normalization_meta_json":fallback(field(row,"normalization_meta_json"),"{}"),"normalized_at":field(row,"normalized_at")})
        } else {
            let old = field(row, "translated_text");
            let unchanged = !old.is_empty() && old == imported;
            let old_html = field(row, "translated_html");
            let html = if unchanged && !old_html.is_empty() {
                old_html.to_owned()
            } else {
                text_to_html(imported)
            };
            let status = if unchanged {
                fallback(field(row, "translation_status"), "translated")
            } else {
                "edited"
            };
            json!({"translated_text":imported,"translated_html":html,"translation_status":status,"translation_source_hash":if unchanged&&same{field(row,"translation_source_hash")}else{""},"translation_edited_at":if !unchanged{edited_at}else if status=="edited"{field(row,"translation_edited_at")}else{""}})
        };
        base.as_object_mut()
            .unwrap()
            .extend(fields.as_object().unwrap().clone());
        rows.push(base);
    }
    Ok(plan(kind, same, rows))
}
