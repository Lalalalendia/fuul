//! Local SQLite fixtures: preview is read-only and snapshot save has real FK identity.
use super::{PreviewRequest, ProjectStore};
use fuul_source_core::boosty::PlanSettings;
use rusqlite::Connection;
use std::{fs, path::PathBuf, time::SystemTime};

fn fixture() -> ProjectStore {
    let conn = Connection::open_in_memory().unwrap();
    conn.execute_batch(r#"
        PRAGMA foreign_keys=ON;
        CREATE TABLE projects(id INTEGER PRIMARY KEY,title_ru TEXT);
        CREATE TABLE project_sources(id INTEGER PRIMARY KEY,project_id INTEGER REFERENCES projects(id),
            source_book_id INTEGER,source_url TEXT,domain TEXT,external_book_id TEXT,toc_count INTEGER,
            is_primary INTEGER,auto_check INTEGER,next_check_at TEXT DEFAULT '',updated_at TEXT DEFAULT '');
        CREATE TABLE source_chapters(project_source_id INTEGER REFERENCES project_sources(id),chapter_index INTEGER,
            chapter_title TEXT,translated_html TEXT,translated_text TEXT,translated_text_len INTEGER,translation_status TEXT);
        CREATE TABLE rulate_chapters(id INTEGER PRIMARY KEY,project_id INTEGER,rulate_chapter_id INTEGER,chapter_number INTEGER,
            toc_order INTEGER,chapter_title TEXT,chapter_html TEXT,text_len INTEGER);
        CREATE TABLE boosty_accounts(id INTEGER PRIMARY KEY);
        CREATE TABLE boosty_subscription_levels(id INTEGER PRIMARY KEY,account_id INTEGER,active INTEGER,name TEXT);
        CREATE TABLE boosty_posts(id INTEGER PRIMARY KEY,project_id INTEGER,account_id INTEGER,
            project_source_id INTEGER REFERENCES project_sources(id),part_number INTEGER,title TEXT,
            first_chapter_index INTEGER,last_chapter_index INTEGER,body_text TEXT,char_count INTEGER,
            scheduled_at TEXT,access_mode TEXT,subscription_level_id INTEGER,status TEXT);
        CREATE TABLE boosty_post_chapters(boosty_post_id INTEGER REFERENCES boosty_posts(id),
            project_source_id INTEGER REFERENCES project_sources(id),chapter_index INTEGER,position INTEGER,block_char_count INTEGER);
        CREATE TABLE boosty_publish_events(boosty_post_id INTEGER REFERENCES boosty_posts(id),event TEXT,details TEXT);
        CREATE TABLE boosty_external_posts(project_id INTEGER,part_number INTEGER,first_chapter_index INTEGER,last_chapter_index INTEGER);
        INSERT INTO projects VALUES(1,'Книга'),(2,'Другая');
        INSERT INTO boosty_accounts VALUES(1);
        INSERT INTO rulate_chapters VALUES
            (1,1,701,301,1,'Глава 301','<h2>Глава 301</h2><p>Снимок 301.</p>',10),
            (2,1,702,302,2,'Глава 302','<p>Снимок 302.</p>',10),
            (3,2,801,301,1,'Глава 301','<p>Чужая книга.</p>',10);
    "#).unwrap();
    ProjectStore { conn }
}

fn request() -> PreviewRequest {
    PreviewRequest {
        settings: PlanSettings {
            project_id: 1,
            account_id: 1,
            project_source_id: 0,
            book_title: String::new(),
            first_part_number: 7,
            first_publish_at: "2027-01-10T18:00".into(),
            interval_days: 1,
            access_mode: "public".into(),
            subscription_level_id: None,
            char_limit: 90_000,
            max_chapters_per_part: None,
        },
        start: 301,
        end: Some(302),
    }
}

fn count(store: &ProjectStore, table: &str) -> i64 {
    store
        .conn
        .query_row(&format!("SELECT COUNT(*) FROM {table}"), [], |r| r.get(0))
        .unwrap()
}

struct Catalog(PathBuf);
impl Catalog {
    fn new() -> Self {
        let path = std::env::temp_dir().join(format!(
            "fuul-boosty-catalog-{}-{}",
            std::process::id(),
            SystemTime::now()
                .duration_since(SystemTime::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        fs::create_dir(&path).unwrap();
        let conn = Connection::open(path.join("china_projects.db")).unwrap();
        conn.execute_batch(r#"
            CREATE TABLE books(id INTEGER PRIMARY KEY,cn_title TEXT,ru_title TEXT,notes TEXT);
            CREATE TABLE book_sources(id INTEGER PRIMARY KEY,book_id INTEGER REFERENCES books(id),domain TEXT,book_url TEXT,
                external_book_id TEXT,chapter_count INTEGER,is_primary INTEGER,last_scan_status TEXT);
        "#).unwrap();
        Self(path)
    }
    fn db(&self) -> PathBuf {
        self.0.join("china_projects.db")
    }
}
impl Drop for Catalog {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

#[test]
fn snapshot_only_preview_and_idempotent_save() {
    let mut store = fixture();
    let catalog = Catalog::new();
    let posts = store.preview_boosty(&request()).unwrap();
    assert_eq!(posts[0].project_source_id, 0);
    assert!(posts[0].body_text.contains("Снимок 302."));
    assert!(!posts[0].body_text.contains("Чужая книга."));
    assert_eq!(count(&store, "project_sources"), 0);
    assert_eq!(count(&store, "boosty_posts"), 0);
    let saved = store.save_boosty_preview(1, &posts, &catalog.db()).unwrap();
    assert!(saved[0]["project_source_id"].as_i64().unwrap() > 0);
    assert_eq!(saved[0]["status"], "ready");
    store.save_boosty_preview(1, &posts, &catalog.db()).unwrap();
    assert_eq!(count(&store, "boosty_posts"), 1);
    assert_eq!(count(&store, "project_sources"), 1);
    assert_eq!(count(&store, "source_chapters"), 0);
    assert_eq!(count(&store, "rulate_chapters"), 3);
    let db = Connection::open(catalog.db()).unwrap();
    assert_eq!(
        db.query_row("SELECT COUNT(*) FROM books", [], |r| r.get::<_, i64>(0))
            .unwrap(),
        1
    );
}

#[test]
fn selected_local_translation_overrides_snapshot_and_fills_gaps() {
    let store = fixture();
    store.conn.execute_batch(r#"
        INSERT INTO project_sources(id,project_id,source_book_id,source_url,domain,external_book_id,toc_count,is_primary,auto_check)
            VALUES(10,1,1,'https://example.test/1','example.test','1',2,1,1);
        INSERT INTO source_chapters VALUES(10,301,'Глава 301','<h2>Глава 301</h2><p>Редакция.</p>','Глава 301

Редакция.',8,'edited');
    "#).unwrap();
    let posts = store.preview_boosty(&request()).unwrap();
    assert_eq!(posts[0].project_source_id, 10);
    assert!(posts[0].body_text.contains("Редакция."));
    assert!(posts[0].body_text.contains("Снимок 302."));
    assert!(!posts[0].body_text.contains("Снимок 301."));
}

#[test]
fn remote_only_save_preserves_original_primary_and_refuses_missing_catalog() {
    let mut store = fixture();
    let catalog = Catalog::new();
    store.conn.execute_batch(r#"
        INSERT INTO project_sources(id,project_id,source_book_id,source_url,domain,external_book_id,toc_count,is_primary,auto_check)
            VALUES(10,1,1,'https://example.test/1','example.test','1',2,1,1);
    "#).unwrap();
    let posts = store.preview_boosty(&request()).unwrap();
    assert!(store
        .save_boosty_preview(1, &posts, &catalog.0.join("absent.db"))
        .is_err());
    assert_eq!(count(&store, "project_sources"), 1);
    store.save_boosty_preview(1, &posts, &catalog.db()).unwrap();
    assert_eq!(
        store
            .conn
            .query_row(
                "SELECT id FROM project_sources WHERE is_primary=1",
                [],
                |r| r.get::<_, i64>(0)
            )
            .unwrap(),
        10
    );
    assert_eq!(
        store
            .conn
            .query_row(
                "SELECT auto_check FROM project_sources WHERE domain='file'",
                [],
                |r| r.get::<_, i64>(0)
            )
            .unwrap(),
        0
    );
}
