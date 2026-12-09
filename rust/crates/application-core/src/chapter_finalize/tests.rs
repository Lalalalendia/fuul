use super::{finalize_deferred_chapter, LocalChapter};
use crate::types::Error;
use fuul_source_core::{chapter_pipeline, epub_export, epub_import};
use fuul_storage_core::queue::Queue;
use serde_json::{json, Map, Value};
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
        let root = std::env::temp_dir().join(format!(
            "fuul-local-finalize-{}-{}-{}",
            std::process::id(),
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap()
                .as_nanos(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&root).unwrap();
        Self(root)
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

fn fixture_book(fixture: &Fixture) -> (PathBuf, String, String, Value) {
    let epub = fixture.0.join("book.epub");
    epub_export::create(&epub, &epub_export::Book {
        title:"书".into(), author:"Author".into(), language:"zh".into(), uuid:"urn:uuid:00000000-0000-0000-0000-000000000001".into(),
        chapters:vec![epub_export::Chapter { filename:"chapter.xhtml".into(), title:"标题".into(),
            content:"<html><body><h1>第一章</h1><p>原文第一段。</p><p>原文第二段。</p></body></html>".into() }],
        resources:Vec::new(), cover:None,
    }).unwrap();
    let chapters = epub_import::inspect_epub(&epub).unwrap();
    let chapter = chapters[0].internal_path.clone();
    let source = epub_import::read_original_chapter(&epub, &chapter).unwrap();
    let prepared = chapter_pipeline::prepare(&source, &chapter, "j0").unwrap();
    (epub, chapter, source, prepared)
}

fn seed(fixture: &Fixture) -> (Queue, String, Vec<Value>) {
    let (epub, chapter, source, prepared) = fixture_book(fixture);
    let hash = prepared["source_hash"].as_str().unwrap().to_owned();
    let atoms = prepared["atoms"].as_array().unwrap();
    assert!(atoms.len() >= 2);
    // Primary response retains all but one source atom.
    let raw = atoms[..atoms.len()-1].iter().enumerate().map(|(i,a)| json!({
        "covers":[a["atom_id"]],"translation":format!("Перевод части {i}. История продолжается.")
    })).collect::<Vec<_>>();
    let primary = chapter_pipeline::finish(
        &source,
        &chapter,
        "j0",
        &hash,
        &serde_json::to_string(&raw).unwrap(),
        None,
        &[],
        1,
        "doc",
        &[],
    )
    .unwrap();
    assert_eq!(primary["status"], "NEEDS_REPAIR");
    let last = atoms.last().unwrap();
    let debt = json!({"debt_id":"repair-a","debt_kind":"missing","job_id":"j0","chapter_path":chapter,
        "payload":{"atom_ids":[last["atom_id"]],"source_texts":[last["source_text"]],
            "render_domain_ids":[last["render_domain_id"]]}});
    let queue = Queue::new().unwrap();
    queue
        .add(
            "parent",
            &json!(["epub", epub.to_str().unwrap(), chapter]),
            0,
            0.0,
        )
        .unwrap();
    queue.claim("primary").unwrap().unwrap();
    let checkpoint =
        json!({"mode":"coverage_v2","coverage":primary["checkpoint"],"source_hash":hash});
    queue
        .defer_debts("parent", "primary", &checkpoint, &[debt], 1.0)
        .unwrap();
    let debts = queue.claim_debts("repair", 24, 12000, 2.0).unwrap();
    (queue, hash, debts)
}

fn input<'a>(
    fixture: &'a Fixture,
    hash: &'a str,
    directory: &'a std::path::Path,
) -> LocalChapter<'a> {
    let _ = fixture;
    LocalChapter {
        parent: "parent",
        worker: "finalizer",
        source_hash: hash,
        chapter_no: 1,
        document: "doc",
        glossary: &[],
        review_directory: directory,
    }
}

#[test]
fn repaired_chapter_is_staged_idempotently_without_marking_task_done() {
    let fixture = Fixture::new();
    let (queue, hash, debts) = seed(&fixture);
    let payload = &debts[0]["payload"];
    let accepted = json!({"repair-a":{"scope_hash":payload["scope_hash"],
        "atom_ids":payload["atom_ids"],"segments":[{"segment_id":"s","covers":payload["atom_ids"],
            "translation":"Последняя часть. Герой продолжил путь."}]}});
    queue
        .complete_debts("repair", accepted.as_object().unwrap(), &Map::new(), 3.0)
        .unwrap();
    queue.claim("finalizer").unwrap().unwrap();
    let directory = fixture.0.join("review");
    let result = finalize_deferred_chapter(&queue, input(&fixture, &hash, &directory)).unwrap();
    assert_eq!(result["status"], "READY_FOR_REVIEW");
    assert!(result["html"].as_str().unwrap().contains("Последняя часть"));
    assert!(result["qc"].is_object());
    assert!(!result["provenance"].as_array().unwrap().is_empty());
    let path = result["review_path"].as_str().unwrap();
    let stored: Value = serde_json::from_slice(&fs::read(path).unwrap()).unwrap();
    assert_eq!(stored["html"], result["html"]);
    let second = finalize_deferred_chapter(&queue, input(&fixture, &hash, &directory)).unwrap();
    assert_eq!(second["review_path"], result["review_path"]);
    assert_eq!(fs::read_dir(&directory).unwrap().count(), 1);
    assert!(queue
        .finalization_view("parent", "finalizer")
        .unwrap()
        .is_some());
    assert!(queue.claim("another").unwrap().is_none());
    assert!(matches!(
        finalize_deferred_chapter(&queue, input(&fixture, "wrong", &directory)),
        Err(Error::InvalidConfiguration)
    ));
    queue.rescue("finalizer", 4.0).unwrap();
    assert_eq!(
        finalize_deferred_chapter(&queue, input(&fixture, &hash, &directory)).unwrap()["status"],
        "STALE_OWNER"
    );
}

#[test]
fn terminal_failed_debt_never_publishes_review() {
    let fixture = Fixture::new();
    let (queue, hash, _) = seed(&fixture);
    let errors = json!({"repair-a":"INTERNAL_SCOPE_MISMATCH"});
    queue
        .complete_debts("repair", &Map::new(), errors.as_object().unwrap(), 3.0)
        .unwrap();
    queue.claim("finalizer").unwrap().unwrap();
    let directory = fixture.0.join("review");
    let result = finalize_deferred_chapter(&queue, input(&fixture, &hash, &directory)).unwrap();
    assert_eq!(result["status"], "RECOVERY_EXHAUSTED");
    assert!(!directory.exists());
}

#[test]
fn original_project_output_revision_and_queue_completion() {
    use crate::{publish_deferred_chapter, PublishChapter};
    use fuul_storage_core::quality_store::QualityStore;
    let fixture = Fixture::new();
    let (queue, hash, debts) = seed(&fixture);
    let payload = &debts[0]["payload"];
    let accepted = json!({"repair-a":{"scope_hash":payload["scope_hash"],
        "atom_ids":payload["atom_ids"],"segments":[{"segment_id":"s","covers":payload["atom_ids"],
            "translation":"Последняя часть. Герой продолжил путь."}]}});
    queue
        .complete_debts("repair", accepted.as_object().unwrap(), &Map::new(), 3.0)
        .unwrap();
    let claim = queue.claim("finalizer").unwrap().unwrap();
    let project = fixture.0.join("project");
    fs::create_dir(&project).unwrap();
    let map = project.join("translation_map.json");
    let review = fixture.0.join("review");
    let publish = || PublishChapter {
        local: input(&fixture, &hash, &review),
        project: &project,
        output_directory: std::path::Path::new("translated"),
        suffix: "_ru.xhtml",
        provider: Some("Gemini"),
        overwrite: false,
        now: 4.0,
    };
    // A corrupt map must not be silently replaced or complete the task.
    fs::write(&map, b"not-json").unwrap();
    assert!(publish_deferred_chapter(&queue, publish()).is_err());
    assert_eq!(fs::read(&map).unwrap(), b"not-json");
    assert!(queue
        .finalization_view("parent", "finalizer")
        .unwrap()
        .is_some());
    fs::write(
        &map,
        br#"{"other.xhtml":{"_ru.xhtml":"translated/other_ru.xhtml"}}"#,
    )
    .unwrap();
    let result = publish_deferred_chapter(&queue, publish()).unwrap();
    assert_eq!(result["status"], "COMPLETED");
    let revision = result["revision_id"].as_i64().unwrap();
    let relative = result["relative_path"].as_str().unwrap();
    let html = fs::read_to_string(project.join(relative)).unwrap();
    assert!(html.contains("Последняя часть"));
    let map: Value = serde_json::from_slice(&fs::read(&map).unwrap()).unwrap();
    let chapter = claim.payload[2].as_str().unwrap();
    assert_eq!(map[chapter]["_ru.xhtml"], relative);
    assert_eq!(map["other.xhtml"]["_ru.xhtml"], "translated/other_ru.xhtml");
    let store = QualityStore::open(&project).unwrap();
    let record = store.revision(revision).unwrap().unwrap();
    assert_eq!(record["translated_content"], html);
    assert_eq!(record["quality_status"], "deterministic_accepted");
    let units = store
        .source_units(record["document_id"].as_str().unwrap())
        .unwrap();
    let provenance = store.provenance(revision).unwrap();
    assert_eq!(
        provenance.len(),
        units
            .iter()
            .filter(|unit| !unit["translation_order"].is_null())
            .count()
    );
    assert!(provenance.iter().all(|edge| units
        .iter()
        .any(|unit| unit["source_unit_id"] == edge["source_unit_id"])));
    assert!(queue
        .finalization_view("parent", "finalizer")
        .unwrap()
        .is_none());
    assert!(queue.claim("another").unwrap().is_none());
    assert_eq!(
        publish_deferred_chapter(&queue, publish()).unwrap()["status"],
        "STALE_OWNER"
    );
}
