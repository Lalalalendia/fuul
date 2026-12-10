use super::super::state::Queue;
use super::{CanonizationReply, DiscoveryReply, DiscoverySource};
use fuul_source_core::epub_export;
use serde_json::{json, Value};
use std::{
    fs,
    path::PathBuf,
    sync::atomic::{AtomicU64, Ordering},
};

static NEXT: AtomicU64 = AtomicU64::new(0);

struct Fixture(PathBuf);
impl Fixture {
    fn new() -> Self {
        let root = std::env::temp_dir().join(format!(
            "fuul-glossary-{}-{}-{}",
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
                uuid: "urn:uuid:00000000-0000-0000-0000-000000000083".into(),
                chapters: [
                    ("one.xhtml", "林月看见神剑。"),
                    ("two.xhtml", "林月拿起神剑。"),
                    ("three.xhtml", "林月走进城。"),
                ]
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
    fn queue(&self) -> Queue {
        let q = Queue::new().unwrap();
        for (i, path) in ["one", "two", "three"].into_iter().enumerate() {
            q.add(
                path,
                &json!(["glossary_batch_task",self.0.join("book.epub"),
                [format!("OEBPS/{path}.xhtml")],{"phase":"discovery"}]),
                0,
                i as f64,
            )
            .unwrap();
        }
        q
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

fn reply(raw: &str) -> DiscoveryReply<'_> {
    DiscoveryReply {
        raw,
        partial: false,
        network_partial: false,
        initial: &[],
        non_terms: &[],
        mode: "supplement",
        canonization_batch_size: 50,
    }
}
fn canon(raw: &str, now: f64) -> CanonizationReply<'_> {
    CanonizationReply {
        raw,
        partial: false,
        network_partial: false,
        force: false,
        now,
    }
}
fn discovery(queue: &Queue, task: &str, worker: &str, raw: &str) -> Value {
    let owned = queue.finalization_view(task, worker).unwrap().unwrap();
    let source = DiscoverySource::load(owned.payload()).unwrap();
    queue
        .settle_glossary_discovery(&owned, &source, reply(raw))
        .unwrap()
        .unwrap()
}

#[test]
fn discovery_barrier_global_evidence_and_canonization_survive_snapshot() {
    let f = Fixture::new();
    let q = f.queue();
    assert_eq!(q.claim("a").unwrap().unwrap().task_id, "one");
    assert_eq!(q.claim("b").unwrap().unwrap().task_id, "two");
    let late = discovery(
        &q,
        "two",
        "b",
        r#"{"林月":{"type":"person","evidence":"林月拿起神剑。"},"神剑":{"type":"item","evidence":"林月拿起神剑。"}}"#,
    );
    assert_eq!(late["transition"]["ready"], false);
    assert_eq!(
        discovery(
            &q,
            "one",
            "a",
            r#"{"林月":{"type":"person","evidence":"林月看见神剑。"},"fake":{"type":"item","evidence":"fake"},"神剑":{"type":"item","evidence":"林月看见神剑。"},"incomplete":"#
        )["discovery"]["partial"],
        true
    );
    let snapshot = f.0.join("queue.sqlite");
    let epub = f.0.join("book.epub");
    q.save_for_epub(&snapshot, &epub).unwrap();
    let q = Queue::restore_for_epub(&snapshot, &epub, 1.0).unwrap();
    assert_eq!(q.claim("c").unwrap().unwrap().task_id, "three");
    let last = discovery(
        &q,
        "three",
        "c",
        r#"{"林月":{"type":"person","evidence":"林月走进城。"}}"#,
    );
    assert_eq!(last["transition"]["unique"], 2);
    assert_eq!(last["transition"]["occurrences"], 5);
    assert_eq!(last["transition"]["duplicates"], 3);
    assert_eq!(last["transition"]["evidence_contexts"], 5);
    assert_eq!(q.enqueue_glossary_canonization(50).unwrap()["ready"], false);
    let task = q.claim("canon").unwrap().unwrap();
    let candidates = task.payload[3]["candidates"].as_array().unwrap();
    assert_eq!(candidates[0]["original"], "林月");
    assert_eq!(candidates[0]["chapter_path"], "OEBPS/one.xhtml");
    assert_eq!(
        candidates[0]["additional_evidence"][0]["chapter_path"],
        "OEBPS/two.xhtml"
    );
    assert_eq!(
        candidates[0]["additional_evidence"][1]["chapter_path"],
        "OEBPS/three.xhtml"
    );
    let owned = q
        .finalization_view(&task.task_id, "canon")
        .unwrap()
        .unwrap();
    let result=q.settle_glossary_canonization(&owned,canon(r#"{"林月":{"rus":"Линь Юэ","note":"имя"},"神剑":{"rus":"Божественный меч","note":"артефакт"},"fake":{"rus":"Ложный","note":""}}"#,2.0)).unwrap().unwrap();
    assert_eq!(result["stats"]["new"], 2);
    assert_eq!(result["rejected"].as_array().unwrap().len(), 1);
    assert_eq!(result["partial"], true);
    assert_eq!(q.glossary_rows("supplement", false).unwrap().len(), 2);
    assert!(q
        .settle_glossary_canonization(&owned, canon("{}", 3.0))
        .unwrap()
        .is_none());
    assert!(q.claim("next").unwrap().is_none());
}

#[test]
fn network_partial_and_stale_owner_never_save_candidates() {
    let f = Fixture::new();
    let q = f.queue();
    q.claim("old").unwrap().unwrap();
    let old = q.finalization_view("one", "old").unwrap().unwrap();
    let source = DiscoverySource::load(old.payload()).unwrap();
    let mut network = reply(r#"{"林月":{"type":"person","evidence":"林月看见神剑。"}}"#);
    network.network_partial = true;
    assert!(q.settle_glossary_discovery(&old, &source, network).is_err());
    assert!(q.finalization_view("one", "old").unwrap().is_some());
    q.rescue("old", 1.0).unwrap();
    q.claim("new").unwrap().unwrap();
    assert!(q
        .settle_glossary_discovery(&old, &source, reply("{}"))
        .unwrap()
        .is_none());
    assert_eq!(discovery(&q, "one", "new", "{}")["discovery"]["total"], 0);
    assert_eq!(q.enqueue_glossary_canonization(50).unwrap()["ready"], false);
}
