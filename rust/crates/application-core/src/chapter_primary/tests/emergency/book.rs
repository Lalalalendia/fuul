use fuul_source_core::{epub_export, epub_import};
use fuul_storage_core::queue::Queue;
use serde_json::json;
use std::path::{Path, PathBuf};

pub(super) fn split_book(root: &Path) -> (Queue, PathBuf, String) {
    let epub = root.join("emergency.epub");
    let paragraphs = [
        "他穿过长长的走廊，看见窗外的树木。",
        "她缓缓推开房门，听到远处传来的声音。",
        "夜幕悄悄落下，村庄里的灯火渐渐亮起。",
        "朋友们坐在桌旁，认真讨论明天的计划。",
    ];
    let body = paragraphs
        .iter()
        .map(|text| format!("<p>{}</p>", text.repeat(9)))
        .collect::<String>();
    epub_export::create(
        &epub,
        &epub_export::Book {
            title: "书".into(),
            author: "Author".into(),
            language: "zh".into(),
            uuid: "urn:uuid:00000000-0000-0000-0000-000000000002".into(),
            chapters: vec![epub_export::Chapter {
                filename: "emergency.xhtml".into(),
                title: "第一章".into(),
                content: format!("<html><body>{body}</body></html>"),
            }],
            resources: Vec::new(),
            cover: None,
        },
    )
    .unwrap();
    let chapter = epub_import::inspect_epub(&epub).unwrap()[0]
        .internal_path
        .clone();
    let queue = Queue::new().unwrap();
    queue
        .add("emergency-parent", &json!(["epub", epub, chapter]), 0, 0.0)
        .unwrap();
    queue.claim("parent-worker").unwrap().unwrap();
    assert!(queue
        .split_emergency(
            "emergency-parent",
            "parent-worker",
            &["first".into(), "second".into()],
            100.0
        )
        .unwrap());
    (queue, epub, chapter)
}
