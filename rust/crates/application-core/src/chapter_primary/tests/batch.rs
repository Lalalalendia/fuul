use super::super::{
    batch::{run, BatchChapter},
    Sender,
};
use super::fixture::Fixture;
use crate::{types::Result, Execution, KeyLease, Request};
use fuul_provider_core::transport::Attempt;
use fuul_source_core::epub_export;
use fuul_storage_core::queue::Queue;
use serde_json::{json, Value};
use std::path::PathBuf;

struct RecordedBatch(Option<Value>);

impl Sender for RecordedBatch {
    async fn send(&mut self, lease: &KeyLease<'_>, request: Request<'_>) -> Result<Execution> {
        let prompt = request.settings["prompt"].as_str().unwrap();
        assert!(prompt.contains("<!-- 0 -->"));
        assert!(prompt.contains("<!-- 2 -->"));
        assert!(prompt.contains("TSEG_000000"));
        assert_eq!(request.settings["allow_incomplete"], false);
        lease
            .execute_with(request, |_| {
                let outcome = self.0.take().expect("unexpected second batch request");
                async move {
                    Ok(Attempt {
                        http_status: Some(200),
                        auth_verified: true,
                        outcome,
                    })
                }
            })
            .await
    }
}

fn batch_book(fixture: &Fixture) -> (Queue, PathBuf) {
    let epub = fixture.root.join("batch.epub");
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
    let queue = Queue::new().unwrap();
    queue
        .add(
            "batch",
            &json!(["epub_batch", epub, ["OEBPS/one.xhtml", "OEBPS/two.xhtml"]]),
            0,
            0.0,
        )
        .unwrap();
    queue.claim("worker").unwrap().unwrap();
    (queue, epub)
}

fn input<'a>(fixture: &'a Fixture, worker: &'a str) -> BatchChapter<'a> {
    BatchChapter {
        task_id: "batch",
        worker,
        request: fixture.input().request,
        custom_prompt: "{text}\n{glossary}\n{format_examples}",
        glossary_context: "",
    }
}

#[tokio::test]
async fn paid_partial_batch_reopens_without_provider_replay() {
    let fixture = Fixture::new();
    let lease = fixture
        .session
        .as_ref()
        .unwrap()
        .lease_key()
        .unwrap()
        .unwrap();
    let (queue, epub) = batch_book(&fixture);
    let mut sender = RecordedBatch(Some(json!({"status":"error","kind":"PARTIAL_GENERATION",
        "reason":"MAX_TOKENS","partial_text":"<!-- 0 --><body><p>Первая глава.</p></body><!-- 1 -->"})));
    let result = run(&lease, &queue, input(&fixture, "worker"), &mut sender)
        .await
        .unwrap();
    assert_eq!(result["status"], "BATCH_PAID");
    assert_eq!(fixture.count(), 1);
    let snapshot = fixture.root.join("batch-recovery.sqlite");
    queue.save_for_epub(&snapshot, &epub).unwrap();
    let recovered = Queue::restore_for_epub(&snapshot, &epub, 100.0).unwrap();
    recovered.claim("new-worker").unwrap().unwrap();
    let result = run(
        &lease,
        &recovered,
        input(&fixture, "new-worker"),
        &mut sender,
    )
    .await
    .unwrap();
    assert_eq!(result["status"], "BATCH_CANDIDATES");
    assert_eq!(result["attempt"]["kind"], "PARTIAL_GENERATION");
    assert_eq!(
        result["chapters"][0]["candidate_html"],
        "<body><p>Первая глава.</p></body>"
    );
    assert!(result["chapters"][1]["candidate_html"].is_null());
    assert_eq!(fixture.count(), 1);
    assert!(recovered
        .finalization_view("batch", "new-worker")
        .unwrap()
        .is_some());
}

#[tokio::test]
async fn batch_provider_stop_and_ambiguous_boundaries_do_not_complete_tasks() {
    let fixture = Fixture::new();
    let lease = fixture
        .session
        .as_ref()
        .unwrap()
        .lease_key()
        .unwrap()
        .unwrap();
    let (queue, _) = batch_book(&fixture);
    let mut sender = RecordedBatch(Some(
        json!({"status":"error","kind":"PROVIDER_UNAVAILABLE","reason":"HTTP 503"}),
    ));
    let result = run(&lease, &queue, input(&fixture, "worker"), &mut sender)
        .await
        .unwrap();
    assert_eq!(result["status"], "PROVIDER_STOP");
    let owned = queue.finalization_view("batch", "worker").unwrap().unwrap();
    assert!(owned.payload()[3]["recovery_checkpoint"].is_null());
    sender.0 = Some(json!({"status":"ok","text":"<!-- 0 -->A<!-- 0 -->B<!-- 2 -->"}));
    let result = run(&lease, &queue, input(&fixture, "worker"), &mut sender)
        .await
        .unwrap();
    assert_eq!(result["status"], "BATCH_PAID");
    let result = run(&lease, &queue, input(&fixture, "worker"), &mut sender)
        .await
        .unwrap();
    assert_eq!(result["status"], "BATCH_BOUNDARIES_INVALID");
    assert_eq!(fixture.count(), 2);
    assert!(queue
        .finalization_view("batch", "worker")
        .unwrap()
        .is_some());
}
