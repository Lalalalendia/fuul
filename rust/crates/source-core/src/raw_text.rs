//! Original direct-text processor contract. A raw task is not an EPUB
//! chapter and never enters chapter publication or structural QA.
use crate::{
    book_text::Result,
    epub_batch::{build_raw_prompt, clean_provider},
    glossary_discovery::OrderedObject,
    source_snapshot,
    translation_context::{self, Scope},
    translation_prompt::safe_format,
    translation_render::prepare_media,
};
use serde_json::Value;

/// Task-specific prompt bypasses the standard glossary/system/QA builder.
pub fn prompt(
    source: &str,
    task_prompt: &str,
    default_prompt: &str,
    glossary: &str,
) -> Result<String> {
    if !task_prompt.is_empty() {
        return Ok(safe_format(task_prompt, &[("text".into(), source.into())]));
    }
    let prepared = prepare_media(source, false);
    let html = prepared["content_with_placeholders"]
        .as_str()
        .ok_or("missing prepared raw text")?;
    Ok(build_raw_prompt(html, default_prompt, glossary))
}

pub fn glossary(
    source: &str,
    glossary: &OrderedObject,
    authority: &Value,
    limit: i64,
) -> Result<String> {
    let prepared = source_snapshot::prepare_source(source, "", "", None);
    let nodes = prepared["visible_text_nodes"]
        .as_array()
        .ok_or("missing visible raw text nodes")?
        .iter()
        .filter_map(Value::as_str)
        .map(str::to_owned)
        .collect::<Vec<_>>();
    let compiled = translation_context::compile(
        &Scope {
            glossary,
            versions: &Vec::new(),
            folder: "",
            authority,
            snapshots: &Value::Null,
            chapter_context_enabled: false,
            chapters: &[],
            nodes: &nodes,
            advisory_limit: limit,
        },
        None,
    )?;
    translation_context::format(&compiled)
}

/// Preserve Python's legacy successful partial policy, but expose the
/// truncation separately at the application boundary.
pub fn response(raw: &str, partial: bool, network_partial: bool) -> Result<String> {
    if network_partial {
        return Err("network-interrupted raw translation".into());
    }
    let cleaned = if partial {
        let clean = clean_provider(raw, false);
        let end = clean
            .rfind("</p>")
            .ok_or("raw partial has no closing paragraph")?;
        clean[..end + 4].to_owned()
    } else {
        clean_provider(raw, true)
    };
    if cleaned.is_empty() {
        return Err("empty raw translation".into());
    }
    Ok(cleaned)
}

#[cfg(test)]
mod tests {
    use super::{prompt, response};

    #[test]
    fn custom_task_bypasses_default_contract() {
        assert_eq!(
            prompt("林月", "Переведи: {text}", "unused", "unused").unwrap(),
            "Переведи: 林月"
        );
        let standard = prompt("林月", "", "Переведи {text}", "").unwrap();
        assert!(standard.contains("DETERMINISTIC QA CONTRACT"));
        assert!(!standard.contains("BATCH CHAPTER"));
    }

    #[test]
    fn partial_response_is_bounded_at_complete_paragraph() {
        assert_eq!(
            response("<p>Готово</p><p>Обрыв", true, false).unwrap(),
            "<p>Готово</p>"
        );
        assert!(response("<p>Готово</p>", true, true).is_err());
        assert!(response("обрыв", true, false).is_err());
        assert!(response("", false, false).is_err());
    }
}
