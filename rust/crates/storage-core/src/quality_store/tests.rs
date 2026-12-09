use super::{QualityStore, Revision};
use serde_json::{json, Value};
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
            "fuul-quality-{}-{}-{}",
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

const SOURCE: &str = "<html><body><p>第一段。</p><p>第二段。</p></body></html>";

#[test]
fn revision_edges_rollback_and_idempotence() {
    let fixture = Fixture::new();
    let mut store = QualityStore::open(&fixture.0).unwrap();
    let source = store
        .register_source("/book\\one.xhtml", SOURCE, 1.0)
        .unwrap();
    let units: Vec<_> = source
        .units
        .iter()
        .filter(|unit| !unit["translation_order"].is_null())
        .collect();
    assert_eq!(units.len(), 2);
    let edges: Vec<Value> = units
        .iter()
        .map(|unit| {
            json!({"source_unit_id":unit["source_unit_id"],
        "source_text":unit["source_text"],"target_slot_id":"merged","target_fragment_id":"f",
        "translated_text":"Объединённый текст","alignment_kind":"MERGED","part_count":2})
        })
        .collect();
    let record = |translated, provenance| Revision {
        original_path: "book/one.xhtml",
        source: SOURCE,
        translated,
        suffix: "_ru.xhtml",
        provider: Some("Gemini"),
        document: Some(&source.document_id),
        provenance,
        quality_status: "review_required",
        now: 2.0,
    };
    let id = store.record_revision(record("Перевод", &edges)).unwrap();
    assert_eq!(
        store.record_revision(record("Перевод", &edges)).unwrap(),
        id
    );
    assert_eq!(store.provenance(id).unwrap().len(), 2);
    assert!(store
        .record_revision(record("Другой перевод", &edges[..1]))
        .is_err());
    assert_eq!(store.revisions("book/one.xhtml").unwrap().len(), 1);
    let mut invalid = edges.clone();
    invalid[1]["translated_text"] = json!("Другой текст");
    assert!(store.record_revision(record("Перевод", &invalid)).is_err());
    assert_eq!(store.provenance(id).unwrap().len(), 2);
    assert_eq!(
        store.revision(id).unwrap().unwrap()["quality_status"],
        "review_required"
    );
    drop(store);
    assert_eq!(
        QualityStore::open(&fixture.0)
            .unwrap()
            .provenance(id)
            .unwrap()
            .len(),
        2
    );
}

#[test]
fn findings_deduplicate_and_reject_foreign_source_atomically() {
    let fixture = Fixture::new();
    let mut store = QualityStore::open(&fixture.0).unwrap();
    let source = store.register_source("one.xhtml", SOURCE, 1.0).unwrap();
    let other = store.register_source("two.xhtml", SOURCE, 1.0).unwrap();
    let revision = store
        .record_revision(Revision {
            original_path: "one.xhtml",
            source: SOURCE,
            translated: "Перевод",
            suffix: "_ru.xhtml",
            provider: None,
            document: Some(&source.document_id),
            provenance: &[],
            quality_status: "pending",
            now: 2.0,
        })
        .unwrap();
    let finding = json!({"code":"TEST","severity":"warning","message":"Проверка","evidence":{"z":1,"a":"文"},
        "source_unit_id":source.units[0]["source_unit_id"]});
    let ids = store
        .add_findings(revision, &[finding.clone(), finding.clone()], 3.0)
        .unwrap();
    assert_eq!(ids[0], ids[1]);
    let mut foreign = finding.clone();
    foreign["source_unit_id"] = other.units[0]["source_unit_id"].clone();
    assert!(store
        .add_findings(
            revision,
            &[
                json!({"code":"NEW","severity":"info","message":"new"}),
                foreign
            ],
            4.0
        )
        .is_err());
    assert_eq!(store.findings(revision, true).unwrap().len(), 1);
    assert_eq!(store.resolve_findings(&ids, 5.0).unwrap(), 1);
    assert!(store.findings(revision, true).unwrap().is_empty());
    assert_ne!(
        store.add_findings(revision, &[finding], 6.0).unwrap()[0],
        ids[0]
    );
}
