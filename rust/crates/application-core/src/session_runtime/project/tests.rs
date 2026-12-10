use super::config::ProjectSettings;
use crate::{
    session_runtime::{RuntimeConfig, SessionRuntime},
    Session,
};
use fuul_provider_core::network::Config;
use fuul_source_core::{epub_batch, epub_export};
use fuul_storage_core::{
    quality_store::QualityStore,
    queue::{BatchSource, Queue},
};
use serde_json::json;
use std::{
    fs,
    path::PathBuf,
    sync::atomic::{AtomicU64, Ordering},
    time::Duration,
};

static NEXT: AtomicU64 = AtomicU64::new(0);

struct Fixture(PathBuf);
impl Fixture {
    fn new() -> Self {
        let root = std::env::temp_dir().join(format!(
            "fuul-project-run-{}-{}-{}",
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
                uuid: "urn:uuid:00000000-0000-0000-0000-000000000080".into(),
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
        Self(root)
    }
    fn config(&self) -> RuntimeConfig {
        RuntimeConfig {
            session_id: "local-fixture".into(),
            project: self.0.clone(),
            epub: self.0.join("book.epub"),
            snapshot: self.0.join("queue.sqlite"),
            max_workers: 1,
            ramp_up: Duration::ZERO,
            monitor: Duration::from_millis(1),
            snapshot_interval: Duration::from_millis(2),
            continue_repairs: true,
        }
    }
    fn paid_batch(&self) -> Queue {
        self.paid_batch_with_first("Он вошёл в комнату.")
    }
    fn paid_batch_with_first(&self, first_translation: &str) -> Queue {
        let queue = Queue::new().unwrap();
        queue
            .add(
                "batch",
                &json!([
                    "epub_batch",
                    self.0.join("book.epub"),
                    ["OEBPS/one.xhtml", "OEBPS/two.xhtml"]
                ]),
                0,
                0.0,
            )
            .unwrap();
        queue.claim("old").unwrap().unwrap();
        let owned = queue.finalization_view("batch", "old").unwrap().unwrap();
        let source = BatchSource::load(owned.payload()).unwrap();
        let prepared = epub_batch::prepare(&source.chapters).unwrap();
        let first = prepared[0]["provider_html"]
            .as_str()
            .unwrap()
            .replace("他走进房间。", first_translation);
        let second = prepared[1]["provider_html"]
            .as_str()
            .unwrap()
            .replace("她打开窗户。", "Она открыла окно.");
        let raw = format!("<!-- 0 -->{first}<!-- 1 -->{second}<!-- 2 -->");
        assert!(queue.save_batch_response(&owned, &source, &raw).unwrap());
        queue
    }
    fn session(&self) -> Session {
        self.session_with_rpd(4)
    }
    fn session_with_rpd(&self, rpd: i64) -> Session {
        Session::open(
            json!({"models":{"test":{"id":"m","rpd":rpd,"rpm":0,"max_output_tokens":8192}},
            "base_timeout":1}),
            &json!({"enabled":true,"type":"http","host":"127.0.0.1","port":1}),
            vec!["synthetic-key".into()],
            &self.0.join("ledger.sqlite"),
            Config::new(2, 0.0),
        )
        .unwrap()
    }
    fn settings(&self) -> ProjectSettings {
        ProjectSettings {
            model_id: "m".into(),
            request: json!({"stream":false}),
            custom_prompt: String::new(),
            output_directory: "translated".into(),
            suffix: "_ru.xhtml".into(),
            provider: "Gemini".into(),
            provider_suffixes: json!({"Gemini":"_ru.xhtml"}),
            overwrite: false,
            allow_provider: false,
            semantic_audit_enabled: true,
            continue_audits: false,
            targeted_repair_enabled: false,
            glossary: Vec::new(),
            versions: Vec::new(),
            authority: json!({"status":"EMPTY_EXPECTED"}),
            snapshots: json!({}),
            context_enabled: false,
            advisory_limit: 24,
            split_soft_target: None,
            chunk_on_error: false,
            fresh_retry: false,
            retry_delay: Duration::from_millis(1),
            max_transient_retries: 3,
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

#[tokio::test]
async fn retained_batch_runs_through_real_manager_to_registered_chapters_without_provider() {
    let f = Fixture::new();
    let queue = f.paid_batch();
    queue.rescue("old", 1.0).unwrap();
    let session = f.session();
    let ledger = session.ledger.clone();
    let runtime = SessionRuntime::fresh(session, queue, f.config()).unwrap();
    let result = runtime.run_project(f.settings()).await.unwrap();
    assert_eq!(result["status"], "EXECUTION_FINISHED");
    assert_eq!(result["work"]["tasks"]["completed"], 2);
    assert_eq!(result["snapshot_saved"], true);
    assert_eq!(result["active_workers"], 0);
    assert_eq!(
        result["driver_report"]["semantic_audit"]["outcomes"]["deferred"],
        2
    );
    let store = QualityStore::open(&f.0).unwrap();
    assert_eq!(store.revisions("OEBPS/one.xhtml").unwrap().len(), 1);
    assert_eq!(store.revisions("OEBPS/two.xhtml").unwrap().len(), 1);
    assert_eq!(ledger.timestamps("synthetic-key", "m").unwrap().len(), 0);
}

#[tokio::test]
async fn local_only_fresh_task_remains_pending_without_provider() {
    let f = Fixture::new();
    let queue = Queue::new().unwrap();
    queue
        .add(
            "fresh",
            &json!(["epub", f.0.join("book.epub"), "OEBPS/one.xhtml"]),
            0,
            0.0,
        )
        .unwrap();
    let session = f.session();
    let ledger = session.ledger.clone();
    let result = SessionRuntime::fresh(session, queue, f.config())
        .unwrap()
        .run_project(f.settings())
        .await
        .unwrap();
    assert_eq!(result["status"], "WORKER_BLOCKED");
    assert_eq!(result["work"]["tasks"]["pending"], 1);
    assert_eq!(ledger.timestamps("synthetic-key", "m").unwrap().len(), 0);
}

mod audit;
mod continuation;
