//! Byte-exact database source EPUB preparation.
use fuul_source_core::{chapter_context::sha, epub_export, epub_import};
use fuul_storage_core::{project_store::fixture_write::TranslationSource, Result};
use std::path::Path;

pub use fuul_source_core::database_source::xhtml;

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
