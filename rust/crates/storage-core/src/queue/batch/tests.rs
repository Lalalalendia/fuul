use super::{BatchSource, Finalization, Queue};
use fuul_source_core::epub_export;
use serde_json::json;
use std::{
    fs,
    path::PathBuf,
    sync::atomic::{AtomicU64, Ordering},
    time::{SystemTime, UNIX_EPOCH},
};

static NEXT: AtomicU64 = AtomicU64::new(0);

struct Fixture(PathBuf);
impl Fixture {
    fn new() -> Self {
        let path = std::env::temp_dir().join(format!(
            "fuul-batch-{}-{}-{}",
            std::process::id(),
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap()
                .as_nanos(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&path).unwrap();
        Self(path)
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

fn book(fixture: &Fixture) -> (PathBuf, Vec<String>) {
    let path = fixture.0.join("batch.epub");
    epub_export::create(
        &path,
        &epub_export::Book {
            title: "书".into(),
            author: "Author".into(),
            language: "zh".into(),
            uuid: "urn:uuid:00000000-0000-0000-0000-000000000003".into(),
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
    (
        path,
        vec!["OEBPS/one.xhtml".into(), "OEBPS/two.xhtml".into()],
    )
}

fn batch(queue: &Queue) -> Finalization {
    queue
        .add(
            "batch",
            &json!(["epub_batch", "book.epub", ["one", "two", "three"]]),
            0,
            0.0,
        )
        .unwrap();
    queue.claim("worker").unwrap().unwrap();
    queue.finalization_view("batch", "worker").unwrap().unwrap()
}

#[test]
fn original_batch_partition_preserves_failed_id_and_history() {
    let queue = Queue::new().unwrap();
    let old = batch(&queue);
    queue
        .requeue(
            "batch",
            "worker",
            super::super::Requeue::Retry,
            None,
            Some("VALIDATION"),
            1.0,
        )
        .unwrap();
    queue.claim("worker2").unwrap().unwrap();
    let current = queue
        .finalization_view("batch", "worker2")
        .unwrap()
        .unwrap();
    let success = vec![
        ("done-one".into(), "one".into()),
        ("done-three".into(), "three".into()),
    ];
    let failed = vec!["two".into()];
    assert!(!queue
        .replace_batch_results(&old, &success, &failed)
        .unwrap());
    assert!(queue
        .replace_batch_results(&current, &success, &failed)
        .unwrap());
    let residual = queue
        .finalization_view("batch", "worker2")
        .unwrap()
        .unwrap();
    assert_eq!(residual.payload(), &json!(["epub", "book.epub", "two"]));
    assert_eq!(
        queue.history("batch").unwrap()["errors"],
        json!({"VALIDATION":1})
    );
    assert!(queue.claim("other").unwrap().is_none());
    assert!(!queue
        .replace_batch_results(&current, &success, &failed)
        .unwrap());
}

#[test]
fn invalid_partition_and_duplicate_child_are_atomic() {
    let queue = Queue::new().unwrap();
    let old = batch(&queue);
    assert!(queue
        .replace_batch_results(&old, &[("x".into(), "one".into())], &["three".into()])
        .is_err());
    queue
        .add("occupied", &json!(["epub", "another.epub", "a"]), 0, 10.0)
        .unwrap();
    let success = vec![
        ("done-one".into(), "one".into()),
        ("occupied".into(), "two".into()),
    ];
    assert!(queue
        .replace_batch_results(&old, &success, &["three".into()])
        .is_err());
    assert!(queue.finalization_view("batch", "worker").unwrap().as_ref() == Some(&old));
    assert!(queue
        .add("done-one", &json!(["epub", "book.epub", "extra"]), 0, 10.0)
        .unwrap());
}

#[test]
fn multiple_failed_and_all_success_follow_original_payload_shape() {
    let queue = Queue::new().unwrap();
    let old = batch(&queue);
    assert!(queue
        .replace_batch_results(
            &old,
            &[("done-one".into(), "one".into())],
            &["two".into(), "three".into()]
        )
        .unwrap());
    let current = queue.finalization_view("batch", "worker").unwrap().unwrap();
    assert_eq!(
        current.payload(),
        &json!(["epub_batch", "book.epub", ["two", "three"]])
    );
    assert!(queue
        .replace_batch_results(
            &current,
            &[
                ("done-two".into(), "two".into()),
                ("done-three".into(), "three".into())
            ],
            &[]
        )
        .unwrap());
    assert!(queue
        .finalization_view("batch", "worker")
        .unwrap()
        .is_none());
    assert!(queue.claim("other").unwrap().is_none());
}

#[test]
fn paid_batch_response_survives_queue_snapshot_and_owner_change() {
    let fixture = Fixture::new();
    let (epub, chapters) = book(&fixture);
    let queue = Queue::new().unwrap();
    queue
        .add("batch", &json!(["epub_batch", epub, chapters]), 0, 0.0)
        .unwrap();
    queue.claim("old-worker").unwrap().unwrap();
    let owned = queue
        .finalization_view("batch", "old-worker")
        .unwrap()
        .unwrap();
    let source = BatchSource::load(owned.payload()).unwrap();
    let raw = "<!-- 0 --><body>А</body><!-- 1 -->";
    assert!(queue.save_batch_response(&owned, &source, raw).unwrap());
    assert!(!queue.save_batch_response(&owned, &source, raw).unwrap());
    let snapshot = fixture.0.join("queue.sqlite");
    queue.save_for_epub(&snapshot, &epub).unwrap();
    let reopened = Queue::restore_for_epub(&snapshot, &epub, 100.0).unwrap();
    reopened.claim("new-worker").unwrap().unwrap();
    let saved = reopened
        .finalization_view("batch", "new-worker")
        .unwrap()
        .unwrap();
    let cp = &saved.payload()[3]["recovery_checkpoint"];
    assert_eq!(cp["raw_response"], raw);
    assert_eq!(cp["source_hashes"], source.hashes());
    assert!(reopened
        .replace_batch_results(
            &saved,
            &[("done-one".into(), chapters[0].clone())],
            &[chapters[1].clone()]
        )
        .unwrap());
    let residual = reopened
        .finalization_view("batch", "new-worker")
        .unwrap()
        .unwrap();
    assert_eq!(residual.payload(), &json!(["epub", epub, chapters[1]]));
    assert!(residual.payload()[3]["recovery_checkpoint"].is_null());
}
