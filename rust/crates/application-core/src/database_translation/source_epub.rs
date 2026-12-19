//! Byte-exact database source EPUB preparation.
use fuul_source_core::{chapter_context::sha, epub_export, epub_import};
use fuul_storage_core::{project_store::fixture_write::TranslationSource, Result};
use std::path::Path;

fn escape(text: &str) -> String {
    text.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
}

/// Byte-exact equivalent of the original Python source_text_to_xhtml.
pub fn xhtml(title: &str, text: &str) -> String {
    let title = escape(title);
    let body = text
        .replace("\r\n", "\n")
        .replace('\r', "\n")
        .split('\n')
        .map(|line| {
            if line.is_empty() {
                "<p><br/></p>".to_owned()
            } else {
                format!("<p>{}</p>", escape(line))
            }
        })
        .collect::<Vec<_>>()
        .join("\n");
    format!("<?xml version=\"1.0\" encoding=\"utf-8\"?>\n<html xmlns=\"http://www.w3.org/1999/xhtml\">\n<head><title>{title}</title></head>\n<body><h1>{title}</h1>\n{body}</body>\n</html>")
}

pub(super) fn describe(source: &TranslationSource) -> (String, String, String) {
    let chapter = format!(
        "OEBPS/chapters/chapter_{:06}.xhtml",
        source.identity().chapter
    );
    let content = xhtml(source.title(), source.text());
    let hash = sha(&content);
    (chapter, content, hash)
}

pub(super) fn create(source: &TranslationSource, epub: &Path) -> Result<(String, String, String)> {
    let relative = format!("chapters/chapter_{:06}.xhtml", source.identity().chapter);
    let (chapter, content, hash) = describe(source);
    epub_export::create(
        epub,
        &epub_export::Book {
            title: source.title().to_owned(),
            author: "Full Cycle App".into(),
            language: "zh".into(),
            uuid: "00000000-0000-0000-0000-000000000001".into(),
            chapters: vec![epub_export::Chapter {
                filename: relative,
                content: content.clone(),
                title: source.title().to_owned(),
            }],
            resources: Vec::new(),
            cover: None,
        },
    )?;
    if epub_import::read_original_chapter(epub, &chapter)? != content {
        return Err("database source EPUB readback differs".into());
    }
    Ok((chapter, content, hash))
}
