use super::GlossaryProject;
use crate::queue::{
    glossary::{CanonizationReply, DiscoveryReply, DiscoverySource},
    Queue,
};
use fuul_source_core::epub_export;
use rusqlite::Connection;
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
            "fuul-glossary-project-{}-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&root).unwrap();
        let db = Connection::open(root.join("projects.sqlite3")).unwrap();
        db.execute_batch("CREATE TABLE projects(id INTEGER PRIMARY KEY,account_id INTEGER,is_pinned INTEGER,lifecycle_status TEXT,translation_prompt_name TEXT,translation_prompt_text TEXT);
            CREATE TABLE project_sources(id INTEGER PRIMARY KEY,project_id INTEGER);
            CREATE TABLE source_chapters(edited_source_text TEXT,translation_status TEXT,translated_text TEXT);
            CREATE TABLE project_glossary(project_id INTEGER,original TEXT,rus TEXT,note TEXT,updated_at TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE(project_id,original));
            CREATE TABLE project_glossary_chapters(project_id INTEGER,project_source_id INTEGER,source_chapter_index INTEGER,processed_at TEXT DEFAULT CURRENT_TIMESTAMP,PRIMARY KEY(project_id,project_source_id,source_chapter_index));
            INSERT INTO projects(id) VALUES(1),(2);
            INSERT INTO project_sources VALUES(7,1),(8,2);
            INSERT INTO project_glossary(project_id,original,rus,note) VALUES(1,'旧','Старый',''),(2,'other','Другой','');").unwrap();
        fs::write(
            root.join("project_glossary.json"),
            r#"[{"original":"旧","rus":"Старый","note":""}]"#,
        )
        .unwrap();
        fs::write(
            root.join("glossary_generation_map.json"),
            r#"["OEBPS/chapter_1.xhtml"]"#,
        )
        .unwrap();
        epub_export::create(
            &root.join("book.epub"),
            &epub_export::Book {
                title: "书".into(),
                author: "Author".into(),
                language: "zh".into(),
                uuid: "urn:uuid:00000000-0000-0000-0000-000000000087".into(),
                chapters: vec![epub_export::Chapter {
                    filename: "chapter_2.xhtml".into(),
                    title: "Two".into(),
                    content: "<html><body><p>林月走进城。</p></body></html>".into(),
                }],
                resources: Vec::new(),
                cover: None,
            },
        )
        .unwrap();
        Self(root)
    }

    fn target(&self) -> GlossaryProject {
        GlossaryProject {
            database: self.0.join("projects.sqlite3"),
            project_id: 1,
            source_id: 7,
        }
    }

    fn queue(&self) -> Queue {
        let queue = Queue::new().unwrap();
        queue.add("discovery",&json!(["glossary_batch_task",self.0.join("book.epub"),["OEBPS/chapter_2.xhtml"],{"phase":"discovery"}]),0,0.0).unwrap();
        let target = self.target();
        queue
            .bind_glossary_project(
                &target.scope(&self.0, "supplement").unwrap(),
                &target.initial_rows(&self.0).unwrap(),
            )
            .unwrap();
        queue
    }

    fn complete(&self, queue: &Queue) {
        queue.claim("a").unwrap().unwrap();
        let owned = queue.finalization_view("discovery", "a").unwrap().unwrap();
        let source = DiscoverySource::load(owned.payload()).unwrap();
        queue
            .settle_glossary_discovery(
                &owned,
                &source,
                DiscoveryReply {
                    raw: r#"{"林月":{"type":"person","evidence":"林月走进城。"}}"#,
                    partial: false,
                    network_partial: false,
                    initial: &[],
                    non_terms: &[],
                    mode: "supplement",
                    canonization_batch_size: 50,
                },
            )
            .unwrap()
            .unwrap();
        let claim = queue.claim("b").unwrap().unwrap();
        let owned = queue
            .finalization_view(&claim.task_id, "b")
            .unwrap()
            .unwrap();
        queue
            .settle_glossary_canonization(
                &owned,
                CanonizationReply {
                    raw: r#"{"林月":{"rus":"Линь Юэ","note":"имя"}}"#,
                    partial: false,
                    network_partial: false,
                    force: false,
                    now: 2.0,
                },
            )
            .unwrap()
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

#[test]
fn promotion_preserves_initial_terms_coverage_and_other_project() {
    let f = Fixture::new();
    let target = f.target();
    let scope = target.scope(&f.0, "supplement").unwrap();
    let queue = f.queue();
    assert!(queue.export_project_glossary(&scope, "supplement").is_err());
    let changed_mode = target.scope(&f.0, "update").unwrap();
    assert!(queue.check_glossary_project(&changed_mode).is_err());
    f.complete(&queue);
    let snapshot = f.0.join("queue.sqlite");
    queue
        .save_for_epub(&snapshot, &f.0.join("book.epub"))
        .unwrap();
    let queue = Queue::restore_for_epub(&snapshot, &f.0.join("book.epub"), 3.0).unwrap();
    let export = queue.export_project_glossary(&scope, "supplement").unwrap();
    assert_eq!(target.promote(&f.0, &export).unwrap()["terms"], 2);
    assert_eq!(target.promote(&f.0, &export).unwrap()["terms"], 2);
    let file: Value =
        serde_json::from_slice(&fs::read(f.0.join("project_glossary.json")).unwrap()).unwrap();
    assert_eq!(file.as_array().unwrap().len(), 2);
    let map: Value =
        serde_json::from_slice(&fs::read(f.0.join("glossary_generation_map.json")).unwrap())
            .unwrap();
    assert_eq!(
        map,
        json!(["OEBPS/chapter_1.xhtml", "OEBPS/chapter_2.xhtml"])
    );
    let db = Connection::open(&target.database).unwrap();
    assert_eq!(
        db.query_row(
            "SELECT COUNT(*) FROM project_glossary WHERE project_id=1",
            [],
            |r| r.get::<_, i64>(0)
        )
        .unwrap(),
        2
    );
    assert_eq!(
        db.query_row(
            "SELECT rus FROM project_glossary WHERE project_id=2",
            [],
            |r| r.get::<_, String>(0)
        )
        .unwrap(),
        "Другой"
    );
    assert_eq!(
        db.query_row(
            "SELECT source_chapter_index FROM project_glossary_chapters WHERE project_id=1",
            [],
            |r| r.get::<_, i64>(0)
        )
        .unwrap(),
        2
    );
}

#[test]
fn edited_mirror_and_wrong_source_are_rejected_without_overwrite() {
    let f = Fixture::new();
    let target = f.target();
    let queue = f.queue();
    f.complete(&queue);
    let export = queue
        .export_project_glossary(&target.scope(&f.0, "supplement").unwrap(), "supplement")
        .unwrap();
    let edited = r#"[{"original":"旧","rus":"Ручная правка","note":""}]"#;
    fs::write(f.0.join("project_glossary.json"), edited).unwrap();
    assert!(target.promote(&f.0, &export).is_err());
    assert_eq!(
        fs::read_to_string(f.0.join("project_glossary.json")).unwrap(),
        edited
    );
    let mut wrong = f.target();
    wrong.source_id = 8;
    assert!(wrong.promote(&f.0, &export).is_err());
}
