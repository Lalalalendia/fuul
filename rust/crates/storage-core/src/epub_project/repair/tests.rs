use super::{promote, RepairPublication};
use crate::quality_store::{QualityStore, Revision};
use fuul_source_core::{epub_batch::BatchGlossary, epub_export, epub_import};
use serde_json::{json, Value};
use std::{
    fs,
    path::PathBuf,
    sync::atomic::{AtomicU64, Ordering},
};

static NEXT: AtomicU64 = AtomicU64::new(0);
const CHAPTER: &str = "OEBPS/one.xhtml";
const DRAFT: &str = "<html><body><p>Он открыл дверь.</p></body></html>";
const FINAL: &str = "<html><body><p>Он не открыл дверь.</p></body></html>";

struct Fixture {
    root: PathBuf,
    epub: PathBuf,
    output: PathBuf,
    source: String,
    revision: i64,
    candidate: i64,
}
impl Fixture {
    fn new() -> Self {
        let root = std::env::temp_dir().join(format!(
            "fuul-promote-{}-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&root).unwrap();
        let epub = root.join("book.epub");
        epub_export::create(
            &epub,
            &epub_export::Book {
                title: "书".into(),
                author: "Author".into(),
                language: "zh".into(),
                uuid: "urn:uuid:00000000-0000-0000-0000-000000000075".into(),
                chapters: vec![epub_export::Chapter {
                    filename: "one.xhtml".into(),
                    title: "第一章".into(),
                    content: "<html><body><p>他没有开门。</p></body></html>".into(),
                }],
                resources: Vec::new(),
                cover: None,
            },
        )
        .unwrap();
        let source = epub_import::read_original_chapter(&epub, CHAPTER).unwrap();
        let mut store = QualityStore::open(&root).unwrap();
        let units = store.register_source(CHAPTER, &source, 1.0).unwrap();
        let unit = units
            .units
            .iter()
            .find(|u| !u["translation_order"].is_null())
            .unwrap();
        let edges = [
            json!({"source_unit_id":unit["source_unit_id"],"source_text":unit["source_text"],
            "target_slot_id":"S0","target_fragment_id":"F0","translated_text":"Он открыл дверь.",
            "alignment_kind":"EXACT","target_dom_path":"/body/p[0]/text()[0]"}),
        ];
        let revision = store
            .record_revision(Revision {
                original_path: CHAPTER,
                source: &source,
                translated: DRAFT,
                suffix: "_ru.xhtml",
                provider: Some("Gemini"),
                document: Some(&units.document_id),
                provenance: &edges,
                quality_status: "review_required",
                now: 2.0,
            })
            .unwrap();
        store.persist_semantic_audit(revision,&json!({"completed":true,"findings":[
            {"source_unit_id":unit["source_unit_id"],"code":"SEMANTIC_NEGATION","severity":"high","message":"Потеряно отрицание.",
             "evidence":{"finding_key":"SF_negation","target_slot_id":"S0","source_excerpt":"没有","translation_excerpt":"открыл",
                 "confidence":0.99,"repair_allowed":true,"uncertain":false,"effective_evidence_basis":"SOURCE_EXPLICIT"}},
            {"code":"OTHER_WARNING","severity":"warning","message":"Нужна проверка.","evidence":{"uncertain":true}}
        ]}),3.0).unwrap();
        let draft = store.prepare_repair(revision).unwrap().unwrap();
        let saved = store
            .save_repair_candidate(
                &draft,
                &json!({"S0":"Он не открыл дверь."}),
                &context(),
                4.0,
            )
            .unwrap();
        let candidate = saved["candidate_id"].as_i64().unwrap();
        let scope = store
            .prepare_repair_verification(candidate)
            .unwrap()
            .unwrap();
        let raw=json!({"verdicts":[{"finding_key":"SF_negation","target_slot_id":"S0","status":"RESOLVED",
            "repaired_excerpt":"не открыл","reason":"Проверено."}]}).to_string();
        assert_eq!(
            store
                .save_repair_verdict(&scope, Some(&raw), None, 5.0)
                .unwrap()["status"],
            "VERIFIED_AWAITING_PROMOTION"
        );
        let output = root.join("translated/OEBPS/one_ru.xhtml");
        fs::create_dir_all(output.parent().unwrap()).unwrap();
        fs::write(&output, DRAFT).unwrap();
        fs::write(
            root.join("translation_map.json"),
            json!({CHAPTER:{"_ru.xhtml":"translated/OEBPS/one_ru.xhtml"}}).to_string(),
        )
        .unwrap();
        Self {
            root,
            epub,
            output,
            source,
            revision,
            candidate,
        }
    }
    fn input(&self) -> RepairPublication<'_> {
        RepairPublication {
            project: &self.root,
            output_directory: std::path::Path::new("translated"),
            epub: self.epub.to_str().unwrap(),
            candidate_id: self.candidate,
            now: 6.0,
        }
    }
}
impl Drop for Fixture {
    fn drop(&mut self) {
        if let Err(error) = fs::remove_dir_all(&self.root) {
            if !std::thread::panicking() {
                panic!("fixture cleanup: {error}");
            }
        }
    }
}
fn context() -> BatchGlossary<'static> {
    static EMPTY: std::sync::LazyLock<Vec<(String, Value)>> = std::sync::LazyLock::new(Vec::new);
    static AUTH: std::sync::LazyLock<Value> =
        std::sync::LazyLock::new(|| json!({"status":"EMPTY_EXPECTED"}));
    static MEM: std::sync::LazyLock<Value> = std::sync::LazyLock::new(|| json!({}));
    BatchGlossary {
        glossary: &EMPTY,
        versions: &EMPTY,
        folder: "fixture",
        authority: &AUTH,
        snapshots: &MEM,
        enabled: false,
        advisory_limit: 24,
    }
}

#[test]
fn promotion_replays_db_commit_without_duplicate_revision_or_losing_warning() {
    let f = Fixture::new();
    let mut store = QualityStore::open(&f.root).unwrap();
    let candidate = store.repair_candidate(f.candidate).unwrap().unwrap();
    // Simulate process failure after DB commit but before the local file write.
    let result = store.promote_repair(&candidate, &context(), 6.0).unwrap();
    let revision = result["revision_id"].as_i64().unwrap();
    assert_eq!(fs::read_to_string(&f.output).unwrap(), DRAFT);
    drop(store);
    assert_eq!(
        promote(f.input(), &context()).unwrap()["revision_id"],
        revision
    );
    assert_eq!(
        promote(f.input(), &context()).unwrap()["revision_id"],
        revision
    );
    let store = QualityStore::open(&f.root).unwrap();
    assert_eq!(fs::read_to_string(&f.output).unwrap(), FINAL);
    assert_eq!(store.revisions(CHAPTER).unwrap().len(), 2);
    assert_eq!(
        store.revision(f.revision).unwrap().unwrap()["translated_content"],
        DRAFT
    );
    assert_eq!(
        store.revision(revision).unwrap().unwrap()["quality_status"],
        "review_required"
    );
    let unresolved = store.findings(revision, true).unwrap();
    assert_eq!(unresolved.len(), 1);
    assert_eq!(unresolved[0]["check_code"], "OTHER_WARNING");
    assert_eq!(
        store.provenance(revision).unwrap()[0]["origin"],
        "targeted_repair"
    );
    assert_eq!(
        store.repair_candidate(f.candidate).unwrap().unwrap()["verification_status"],
        "accepted"
    );
}

#[test]
fn changed_local_file_or_newer_revision_blocks_promotion() {
    let f = Fixture::new();
    fs::write(&f.output, "manual edit").unwrap();
    assert!(promote(f.input(), &context()).is_err());
    let mut store = QualityStore::open(&f.root).unwrap();
    assert_eq!(store.revisions(CHAPTER).unwrap().len(), 1);
    assert_eq!(
        store.repair_candidate(f.candidate).unwrap().unwrap()["verification_status"],
        "pending"
    );
    fs::write(&f.output, DRAFT).unwrap();
    let old = store.revision(f.revision).unwrap().unwrap();
    let provenance = store.provenance(f.revision).unwrap();
    store
        .record_revision(Revision {
            original_path: CHAPTER,
            source: &f.source,
            translated: "<p>Новая редакция.</p>",
            suffix: "_ru.xhtml",
            provider: None,
            document: old["document_id"].as_str(),
            provenance: &provenance,
            quality_status: "review_required",
            now: 6.0,
        })
        .unwrap();
    assert!(promote(f.input(), &context()).is_err());
    assert_eq!(fs::read_to_string(&f.output).unwrap(), DRAFT);
    assert_eq!(store.revisions(CHAPTER).unwrap().len(), 2);
}
