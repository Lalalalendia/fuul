use fuul_source_core::{chapter_pipeline, epub_export, epub_import, translation_atoms};
use serde_json::Value;
use std::path::{Path, PathBuf};

pub(super) fn build(root: &Path) -> (PathBuf, String, Vec<Value>) {
    let epub = root.join("book.epub");
    epub_export::create(&epub,&epub_export::Book {
        title:"书".into(),author:"Author".into(),language:"zh".into(),
        uuid:"urn:uuid:00000000-0000-0000-0000-000000000001".into(),
        chapters:vec![epub_export::Chapter {filename:"chapter.xhtml".into(),title:"标题".into(),
            content:"<html><body><h1>第一章</h1><p>原文第一段。</p><p>原文第二段。</p></body></html>".into()}],
        resources:Vec::new(),cover:None
    }).unwrap();
    let chapter = epub_import::inspect_epub(&epub).unwrap()[0]
        .internal_path
        .clone();
    let source = epub_import::read_original_chapter(&epub, &chapter).unwrap();
    let prepared = chapter_pipeline::prepare(&source, &chapter, "j0").unwrap();
    let rows = translation_atoms::domain_rows(prepared["atoms"].as_array().unwrap());
    assert!(rows.len() >= 2);
    (epub, chapter, rows)
}

pub(super) fn build_batch(root: &Path) -> PathBuf {
    let epub = root.join("batch.epub");
    epub_export::create(
        &epub,
        &epub_export::Book {
            title: "书".into(),
            author: "Author".into(),
            language: "zh".into(),
            uuid: "urn:uuid:00000000-0000-0000-0000-000000000004".into(),
            chapters: [("one.xhtml", "他走进房间。"), ("two.xhtml", "她打开窗户。")]
                .into_iter()
                .map(|(filename, text)| epub_export::Chapter {
                    filename: filename.into(),
                    title: filename.into(),
                    content: format!("<html><body><p>{text}</p></body></html>"),
                })
                .collect(),
            resources: Vec::new(),
            cover: None,
        },
    )
    .unwrap();
    epub
}
