//! Integration using actual EPUB members and recoverable queue snapshots.
use super::{AssemblyTarget, Queue, Requeue};
use crate::quality_store::QualityStore;
use fuul_source_core::{emergency_chunk, epub_export, epub_import};
use serde_json::{json, Value};
use std::{
    fs,
    path::{Path, PathBuf},
    sync::atomic::{AtomicU64, Ordering},
    time::{SystemTime, UNIX_EPOCH},
};

static NEXT: AtomicU64 = AtomicU64::new(0);

struct Fixture(PathBuf);
impl Fixture {
    fn new() -> Self {
        let path = std::env::temp_dir().join(format!(
            "fuul-emergency-{}-{}-{}",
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

fn book(root: &Path, name: &str) -> (PathBuf, String) {
    let path = root.join(name);
    epub_export::create(
        &path,
        &epub_export::Book {
            title: "书".into(),
            author: "Author".into(),
            language: "zh".into(),
            uuid: "urn:uuid:00000000-0000-0000-0000-000000000001".into(),
            chapters: vec![epub_export::Chapter {
                filename: "one.xhtml".into(),
                title: "第一章".into(),
                content: format!(
                    "<html><body><p>{}</p><p>{}</p></body></html>",
                    "甲".repeat(300),
                    "乙".repeat(300)
                ),
            }],
            resources: Vec::new(),
            cover: None,
        },
    )
    .unwrap();
    let chapter = epub_import::inspect_epub(&path).unwrap()[0]
        .internal_path
        .clone();
    (path, chapter)
}

fn ids() -> Vec<String> {
    vec!["left".into(), "right".into()]
}

fn complete_parts(queue: &Queue) {
    for worker in ["one", "two"] {
        let claim = queue.claim(worker).unwrap().unwrap();
        assert_eq!(claim.payload[0], "epub_chunk");
        assert_eq!(claim.payload[5], 2);
        let text = if claim.payload[4] == 0 {
            "<body><p>Первый фрагмент.</p></body>"
        } else {
            "<body><p>Второй фрагмент.</p></body>"
        };
        assert_eq!(
            queue.history(&claim.task_id).unwrap()["errors"],
            json!({"VALIDATION":1})
        );
        assert!(queue
            .complete(&claim.task_id, worker, Some((text, "gemini")))
            .unwrap());
    }
}

fn target<'a>(project: &'a Path, suffixes: &'a Value) -> AssemblyTarget<'a> {
    AssemblyTarget {
        project,
        output_directory: Path::new("translated"),
        provider_suffixes: suffixes,
        completed_id: "assembled",
        overwrite: false,
        now: 110.0,
    }
}

#[test]
fn emergency_children_are_atomic_and_assembly_survives_failed_map_and_snapshot() {
    let fixture = Fixture::new();
    let (epub, chapter) = book(&fixture.0, "book.epub");
    let queue = Queue::new().unwrap();
    let payload = json!(["epub", epub, chapter]);
    queue.add("parent", &payload, 0, 0.0).unwrap();
    queue.claim("worker").unwrap().unwrap();
    queue
        .requeue(
            "parent",
            "worker",
            Requeue::Retry,
            None,
            Some("VALIDATION"),
            90.0,
        )
        .unwrap();
    queue.claim("worker").unwrap().unwrap();
    // Existing second child ID forces the transaction to roll back the
    // first insert, inherited history and parent state together.
    queue
        .add("occupied", &json!(["epub", "other", "different"]), 0, 100.0)
        .unwrap();
    assert!(queue
        .split_emergency(
            "parent",
            "worker",
            &["left".into(), "occupied".into()],
            100.0
        )
        .is_err());
    assert_eq!(queue.history("left").unwrap()["total_count"], 0);
    assert!(queue
        .finalization_view("parent", "worker")
        .unwrap()
        .is_some());
    assert!(!queue
        .split_emergency("parent", "stale", &ids(), 100.0)
        .unwrap());
    assert!(queue
        .split_emergency("parent", "worker", &ids(), 100.0)
        .unwrap());
    complete_parts(&queue);
    assert_eq!(queue.ready_chunk_sets().unwrap().len(), 1);
    let snap = fixture.0.join("queue.sqlite");
    queue.save_for_epub(&snap, &epub).unwrap();
    let recovered = Queue::restore_for_epub(&snap, &epub, 105.0).unwrap();
    let set = recovered.ready_chunk_sets().unwrap().pop().unwrap();
    assert_eq!(set.task_ids(), ids());
    let project = fixture.0.join("project");
    fs::create_dir(&project).unwrap();
    let map = project.join("translation_map.json");
    fs::write(&map, b"not-json").unwrap();
    let suffixes = json!({"gemini":"_ru.xhtml"});
    assert!(recovered
        .assemble_chunks(&set, target(&project, &suffixes))
        .is_err());
    assert_eq!(recovered.ready_chunk_sets().unwrap(), vec![set.clone()]);
    assert_eq!(fs::read(&map).unwrap(), b"not-json");
    fs::write(&map, b"{}").unwrap();
    let result = recovered
        .assemble_chunks(&set, target(&project, &suffixes))
        .unwrap()
        .unwrap();
    let path = result["relative_path"].as_str().unwrap();
    let html = fs::read_to_string(project.join(path)).unwrap();
    assert!(html.contains("Первый фрагмент.") && html.contains("Второй фрагмент."));
    let store = QualityStore::open(&project).unwrap();
    let revision = result["revision_id"].as_i64().unwrap();
    assert_eq!(
        store.revision(revision).unwrap().unwrap()["translated_content"],
        html
    );
    assert!(store.provenance(revision).unwrap().is_empty());
    assert!(recovered.ready_chunk_sets().unwrap().is_empty());
    assert!(recovered
        .assemble_chunks(&set, target(&project, &suffixes))
        .unwrap()
        .is_none());
    assert_eq!(
        recovered.claim("other").unwrap().unwrap().task_id,
        "occupied"
    );
}

fn legacy_chunk(queue: &Queue, epub: &Path, chapter: &str, index: usize, id: &str) {
    let original = epub_import::read_original_chapter(epub, chapter).unwrap();
    let parts = emergency_chunk::plan(&original).unwrap();
    queue
        .add(
            id,
            &json!([
                "epub_chunk",
                epub,
                chapter,
                parts.chunks[index],
                index,
                2,
                parts.prefix,
                parts.suffix
            ]),
            1,
            0.0,
        )
        .unwrap();
    let claim = queue.claim(id).unwrap().unwrap();
    assert_eq!(claim.task_id, id);
    queue
        .complete(id, id, Some(("<body><p>Перевод.</p></body>", "gemini")))
        .unwrap();
}

#[test]
fn legacy_assembly_does_not_mix_books_or_ambiguous_indices() {
    let fixture = Fixture::new();
    let (a, chapter) = book(&fixture.0, "a.epub");
    let (b, other) = book(&fixture.0, "b.epub");
    assert_eq!(chapter, other);
    let queue = Queue::new().unwrap();
    legacy_chunk(&queue, &a, &chapter, 0, "a0");
    legacy_chunk(&queue, &b, &chapter, 1, "b1");
    assert!(queue.ready_chunk_sets().unwrap().is_empty());
    legacy_chunk(&queue, &a, &chapter, 1, "a1");
    let sets = queue.ready_chunk_sets().unwrap();
    assert_eq!(sets.len(), 1);
    assert_eq!(sets[0].task_ids(), vec!["a0", "a1"]);
    legacy_chunk(&queue, &a, &chapter, 0, "duplicate");
    assert!(queue.ready_chunk_sets().unwrap().is_empty());
}
