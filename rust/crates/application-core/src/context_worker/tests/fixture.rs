use crate::Session;
use fuul_provider_core::network::Config;
use fuul_source_core::epub_export;
use fuul_storage_core::queue::Queue;
use serde_json::json;
use std::{
    fs,
    path::PathBuf,
    sync::atomic::{AtomicU64, Ordering},
    time::Duration,
};

static NEXT: AtomicU64 = AtomicU64::new(0);

pub(super) struct Fixture(pub(super) PathBuf);

impl Fixture {
    pub(super) fn new() -> Self {
        let root = std::env::temp_dir().join(format!(
            "fuul-context-{}-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&root).unwrap();
        epub_export::create(
            &root.join("book.epub"),
            &epub_export::Book {
                title: "书".into(),
                author: "Author".into(),
                language: "zh".into(),
                uuid: "urn:uuid:00000000-0000-0000-0000-000000000089".into(),
                chapters: vec![
                    epub_export::Chapter {
                        filename: "one.xhtml".into(),
                        title: "One".into(),
                        content: "<html><body><p>林月走进城。</p></body></html>".into(),
                    },
                    epub_export::Chapter {
                        filename: "two.xhtml".into(),
                        title: "Two".into(),
                        content: "<html><body><p>北冥宗。</p></body></html>".into(),
                    },
                ],
                resources: Vec::new(),
                cover: None,
            },
        )
        .unwrap();
        Self(root)
    }

    pub(super) fn epub(&self) -> PathBuf {
        self.0.join("book.epub")
    }

    pub(super) fn queue(&self) -> Queue {
        let queue = Queue::new().unwrap();
        queue
            .add(
                "batch",
                &json!([
                    "chapter_context_task",
                    self.epub(),
                    ["OEBPS/one.xhtml", "OEBPS/two.xhtml"],
                    {}
                ]),
                0,
                0.0,
            )
            .unwrap();
        queue
    }

    pub(super) fn session(&self) -> Session {
        Session::open(
            json!({"models":{"test":{"id":"m","rpd":20,"rpm":0,"max_output_tokens":8192}}}),
            &json!({}),
            vec!["synthetic-key".into()],
            &self.0.join("rpd.sqlite"),
            Config::new(2, 0.0),
        )
        .unwrap()
    }

    pub(super) fn config(&self) -> crate::session_runtime::RuntimeConfig {
        crate::session_runtime::RuntimeConfig {
            session_id: "context-test".into(),
            project: self.0.clone(),
            epub: self.epub(),
            snapshot: self.0.join("queue.sqlite"),
            max_workers: 1,
            ramp_up: Duration::ZERO,
            monitor: Duration::from_millis(1),
            snapshot_interval: Duration::from_millis(2),
            continue_repairs: false,
        }
    }
}

impl Drop for Fixture {
    fn drop(&mut self) {
        if let Err(error) = fs::remove_dir_all(&self.0) {
            if !std::thread::panicking() {
                panic!("fixture cleanup: {error}");
            }
        }
    }
}
