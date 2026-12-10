use super::GlossarySettings;
use crate::{
    session_runtime::{RuntimeConfig, SessionRuntime},
    Session,
};
use fuul_provider_core::network::Config;
use fuul_source_core::epub_export;
use fuul_storage_core::queue::{glossary::DiscoverySource, Queue};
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
            "fuul-glossary-run-{}-{}-{}",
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
                uuid: "urn:uuid:00000000-0000-0000-0000-000000000086".into(),
                chapters: vec![epub_export::Chapter {
                    filename: "one.xhtml".into(),
                    title: "One".into(),
                    content: "<html><body><p>林月走进城。</p></body></html>".into(),
                }],
                resources: Vec::new(),
                cover: None,
            },
        )
        .unwrap();
        Self(root)
    }

    fn config(&self) -> RuntimeConfig {
        RuntimeConfig {
            session_id: "glossary-fixture".into(),
            project: self.0.clone(),
            epub: self.0.join("book.epub"),
            snapshot: self.0.join("queue.sqlite"),
            max_workers: 1,
            ramp_up: Duration::ZERO,
            monitor: Duration::from_millis(1),
            snapshot_interval: Duration::from_millis(2),
            continue_repairs: false,
        }
    }

    fn session(&self) -> Session {
        Session::open(
            json!({"models":{"test":{"id":"m","rpd":4,"rpm":0,"max_output_tokens":8192}}}),
            &json!({}),
            vec!["synthetic-key".into()],
            &self.0.join("ledger.sqlite"),
            Config::new(2, 0.0),
        )
        .unwrap()
    }

    fn settings(&self) -> GlossarySettings {
        GlossarySettings {
            model_id: "m".into(),
            request: json!({"stream":false}),
            prompt_settings: json!({"glossary_merge_mode":"supplement"}),
            use_system_instruction: false,
            force_accept: false,
            canonization_batch_size: 50,
            allow_provider: false,
            retry_delay: Duration::from_millis(1),
            max_transient_retries: 3,
        }
    }

    fn save(&self, queue: &Queue) {
        queue
            .save_for_epub(&self.config().snapshot, &self.config().epub)
            .unwrap();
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
async fn retained_discovery_and_canonization_resume_without_provider() {
    let f = Fixture::new();
    let queue = Queue::new().unwrap();
    queue
        .add(
            "discovery",
            &json!(["glossary_batch_task",f.config().epub,
        ["OEBPS/one.xhtml"],{"phase":"discovery"}]),
            0,
            0.0,
        )
        .unwrap();
    queue.claim("old").unwrap().unwrap();
    let owned = queue
        .finalization_view("discovery", "old")
        .unwrap()
        .unwrap();
    let source = DiscoverySource::load(owned.payload()).unwrap();
    let reply = json!({"phase":"discovery","source_hashes":source.hashes(),
        "raw":r#"{"林月":{"type":"person","evidence":"林月走进城。"}}"#,
        "partial":false,"initial":[],"non_terms":[],"mode":"supplement","batch_size":50});
    assert!(queue
        .stage_glossary_reply(&owned, &reply)
        .unwrap()
        .is_some());
    assert!(queue
        .stage_glossary_reply(&owned, &reply)
        .unwrap()
        .is_none());
    f.save(&queue);
    let session = f.session();
    let ledger = session.ledger.clone();
    let result = SessionRuntime::resume(session, f.config())
        .unwrap()
        .run_glossary(f.settings())
        .await
        .unwrap();
    assert_eq!(result["status"], "WORKER_BLOCKED");
    assert_eq!(result["work"]["tasks"]["completed"], 1);
    assert_eq!(result["work"]["tasks"]["pending"], 1);
    let queue = Queue::restore_for_epub(&f.config().snapshot, &f.config().epub, 2.0).unwrap();
    let claim = queue.claim("old-canon").unwrap().unwrap();
    assert_eq!(claim.payload[3]["candidates"][0]["original"], "林月");
    let owned = queue
        .finalization_view(&claim.task_id, "old-canon")
        .unwrap()
        .unwrap();
    let reply = json!({"phase":"canonization","force":false,"partial":false,
        "raw":r#"{"林月":{"rus":"Линь Юэ","note":"имя"}}"#});
    assert!(queue
        .stage_glossary_reply(&owned, &reply)
        .unwrap()
        .is_some());
    f.save(&queue);
    let result = SessionRuntime::resume(f.session(), f.config())
        .unwrap()
        .run_glossary(f.settings())
        .await
        .unwrap();
    assert_eq!(result["status"], "EXECUTION_FINISHED");
    assert_eq!(result["work"]["tasks"]["completed"], 2);
    assert_eq!(result["canonical_glossary"][0]["rus"], "Линь Юэ");
    assert!(ledger.timestamps("synthetic-key", "m").unwrap().is_empty());
}

#[tokio::test]
async fn mixed_session_rejected_before_provider_admission() {
    let f = Fixture::new();
    let queue = Queue::new().unwrap();
    queue
        .add(
            "translation",
            &json!(["epub", f.config().epub, "OEBPS/one.xhtml"]),
            0,
            0.0,
        )
        .unwrap();
    let session = f.session();
    let ledger = session.ledger.clone();
    let result = SessionRuntime::fresh(session, queue, f.config())
        .unwrap()
        .run_glossary(f.settings())
        .await;
    assert!(result.is_err());
    assert!(ledger.timestamps("synthetic-key", "m").unwrap().is_empty());
}
