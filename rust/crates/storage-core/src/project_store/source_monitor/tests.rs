//! Both real WAL files, simulated interruption at each commit boundary.
use super::{
    catalog,
    intent::Intent,
    monitor_flag::set_monitor_flag,
    review::{snapshot, source_row},
    settlement,
};
use crate::{
    monitor_journal,
    project_store::{base::ProjectStore, workspace_exchange::Scope},
    Result,
};
use rusqlite::{Connection, TransactionBehavior};
use serde_json::{json, Value};
use std::{
    fs,
    path::PathBuf,
    time::{SystemTime, UNIX_EPOCH},
};

const NOW: i64 = 1787529600;
const CHECKED: &str = "2026-08-24T00:00:00Z";
const SCOPE: Scope = Scope {
    account: 7,
    project: 1,
    source: 2,
};

struct Scratch(PathBuf);

impl Scratch {
    fn new() -> Self {
        let nonce = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let root = std::env::temp_dir().join(format!(
            "fuul-monitor-recovery-{}-{nonce}",
            std::process::id()
        ));
        fs::create_dir_all(root.join("source_parser")).unwrap();
        Self(root.canonicalize().unwrap())
    }

    fn store(&self) -> ProjectStore {
        let conn = Connection::open(self.0.join("projects.sqlite3")).unwrap();
        conn.execute_batch(
            "PRAGMA journal_mode=WAL;
             CREATE TABLE projects(id INTEGER PRIMARY KEY,account_id INTEGER,
                lifecycle_status TEXT,title_ru TEXT,stage TEXT,status TEXT);
             CREATE TABLE project_sources(id INTEGER PRIMARY KEY,project_id INTEGER,
                source_book_id INTEGER,source_url TEXT,domain TEXT,toc_count INTEGER,
                auto_check INTEGER,last_checked_at TEXT,last_success_at TEXT,
                next_check_at TEXT,last_toc_hash TEXT,consecutive_errors INTEGER,
                last_new_chapters INTEGER,last_check_error TEXT,updated_at TEXT);
             CREATE TABLE project_source_catalog_links(project_source_id INTEGER);
             CREATE TABLE source_chapters(project_source_id INTEGER,chapter_index INTEGER,
                source_text TEXT,translated_text TEXT);
             INSERT INTO projects VALUES(1,7,'active','Book','translation','translated');
             INSERT INTO project_sources VALUES(2,1,3,'https://101kks.com/book/123.html',
                '101kks.com',1,1,'','','','',0,4,'','old');
             INSERT INTO source_chapters VALUES(2,1,'original','translation');",
        )
        .unwrap();
        let c = Connection::open(self.0.join("source_parser/china_projects.db")).unwrap();
        c.execute_batch(
            "PRAGMA journal_mode=WAL;
             CREATE TABLE books(id INTEGER PRIMARY KEY,chapter_count INTEGER,updated_at TEXT);
             CREATE TABLE book_sources(id INTEGER PRIMARY KEY,book_id INTEGER,book_url TEXT);
             CREATE TABLE book_toc_entries(id INTEGER PRIMARY KEY,book_id INTEGER,
                source_url TEXT,chapter_index INTEGER,chapter_title TEXT,chapter_url TEXT,
                UNIQUE(book_id,source_url,chapter_url));
             INSERT INTO books VALUES(3,1,'old');
             INSERT INTO book_sources VALUES(4,3,'https://101kks.com/book/123.html');
             INSERT INTO book_toc_entries VALUES(77,3,'https://101kks.com/book/123.html',1,
                'Old title','https://101kks.com/txt/123/9.html');",
        )
        .unwrap();
        ProjectStore { conn }
    }
}

impl Drop for Scratch {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

fn remote() -> Vec<Value> {
    vec![
        json!({"index":1,"title":"Renamed remotely","url":"https://101kks.com/txt/123/9.html"}),
        json!({"index":2,"title":"Next","url":"https://101kks.com/txt/123/10.html"}),
    ]
}

fn current_catalog(root: &Scratch, source: &Value) -> Value {
    catalog::snapshot(&catalog::open(&root.0, false).unwrap(), source).unwrap()
}

fn preserved(root: &Scratch, store: &ProjectStore) {
    let c = catalog::open(&root.0, false).unwrap();
    let title: (i64, String) = c
        .query_row(
            "SELECT id,chapter_title FROM book_toc_entries WHERE chapter_index=1",
            [],
            |row| Ok((row.get(0)?, row.get(1)?)),
        )
        .unwrap();
    assert_eq!(title, (77, "Old title".into()));
    let chapters: (String, String) = store
        .conn
        .query_row(
            "SELECT source_text,translated_text FROM source_chapters",
            [],
            |row| Ok((row.get(0)?, row.get(1)?)),
        )
        .unwrap();
    assert_eq!(chapters, ("original".into(), "translation".into()));
    let project: (String, String) = store
        .conn
        .query_row("SELECT stage,status FROM projects", [], |row| {
            Ok((row.get(0)?, row.get(1)?))
        })
        .unwrap();
    assert_eq!(project, ("translation".into(), "translated".into()));
}

fn interrupted_catalog(root: &Scratch, before: &Value, target: &Value) -> Result<()> {
    let mut c = catalog::open(&root.0, true)?;
    let tx = c.transaction_with_behavior(TransactionBehavior::Immediate)?;
    catalog::append(&tx, &before["source"], target, 1)?;
    tx.commit()?;
    Ok(())
}

#[test]
fn recover_after_catalog_commit_then_replay_completed_intent() {
    let root = Scratch::new();
    let mut store = root.store();
    let before = snapshot(&store.conn, &root.0, SCOPE, CHECKED).unwrap();
    let intent = Intent::new(SCOPE, before.clone(), remote(), NOW, 6);
    let target = intent.endpoints().unwrap();
    monitor_journal::write(&root.0, &intent).unwrap();
    interrupted_catalog(&root, &before, &target.catalog).unwrap();
    assert_eq!(source_row(&store.conn, SCOPE).unwrap(), before["source"]);
    assert_eq!(current_catalog(&root, &before["source"]), target.catalog);
    assert!(monitor_journal::require_clear(&root.0).is_err());
    let refused = crate::archive::create_backup(
        &root.0,
        &root.0.join("stage"),
        &root.0.join("backup.zip"),
        "startup",
        CHECKED,
        CHECKED,
    );
    assert!(refused
        .unwrap_err()
        .to_string()
        .contains("monitor recovery"));
    settlement::recover(&mut store, &root.0).unwrap();
    assert_eq!(source_row(&store.conn, SCOPE).unwrap(), target.source);
    assert_eq!(target.source["last_new_chapters"], 5);
    assert!(!monitor_journal::pending(&root.0).unwrap());
    preserved(&root, &store);

    // Both commits succeeded but the process died before journal removal.
    monitor_journal::write(&root.0, &intent).unwrap();
    settlement::recover(&mut store, &root.0).unwrap();
    assert_eq!(source_row(&store.conn, SCOPE).unwrap(), target.source);
    assert_eq!(current_catalog(&root, &before["source"]), target.catalog);
    assert!(!monitor_journal::pending(&root.0).unwrap());
}

#[test]
fn independent_project_change_blocks_recovery_before_catalog_write() {
    let root = Scratch::new();
    let mut store = root.store();
    let before = snapshot(&store.conn, &root.0, SCOPE, CHECKED).unwrap();
    let intent = Intent::new(SCOPE, before.clone(), remote(), NOW, 6);
    monitor_journal::write(&root.0, &intent).unwrap();
    store
        .conn
        .execute("UPDATE project_sources SET last_new_chapters=99", [])
        .unwrap();
    assert!(settlement::recover(&mut store, &root.0).is_err());
    assert_eq!(current_catalog(&root, &before["source"]), before["catalog"]);
    assert_eq!(
        source_row(&store.conn, SCOPE).unwrap()["last_new_chapters"],
        99
    );
    assert!(monitor_journal::pending(&root.0).unwrap());
    preserved(&root, &store);
}

#[test]
fn normal_save_and_failure_metadata_are_distinct() {
    let root = Scratch::new();
    let mut store = root.store();
    let before = snapshot(&store.conn, &root.0, SCOPE, CHECKED).unwrap();
    let failure =
        settlement::save_failure(&mut store, &root.0, SCOPE, &before, NOW, "temporary").unwrap();
    assert_eq!(failure["next_check_at"], "2026-08-24T00:30:00Z");
    assert_eq!(failure["consecutive_errors"], 1);
    assert_eq!(current_catalog(&root, &before["source"]), before["catalog"]);
    assert!(settlement::save(&mut store, &root.0, SCOPE, &before, remote(), NOW, 6).is_err());
    let due = snapshot(&store.conn, &root.0, SCOPE, "2026-08-24T00:30:00Z").unwrap();
    let saved =
        settlement::save(&mut store, &root.0, SCOPE, &due, remote(), NOW + 1800, 6).unwrap();
    assert_eq!(saved["consecutive_errors"], 0);
    assert_eq!(saved["last_check_error"], "");
    assert_eq!(saved["last_new_chapters"], 5);
    assert_eq!(saved["toc_count"], 2);
    preserved(&root, &store);
}


#[test]
fn monitor_flag_is_scoped_and_compare_and_swap() {
    let root = Scratch::new();
    let mut store = root.store();
    store
        .conn
        .execute(
            "UPDATE project_sources SET next_check_at='2026-08-25T00:00:00Z'",
            [],
        )
        .unwrap();
    let foreign = Scope {
        account: 99,
        ..SCOPE
    };
    assert!(set_monitor_flag(&mut store, &root.0, foreign, true, false).is_err());
    assert!(set_monitor_flag(&mut store, &root.0, SCOPE, false, true).is_err());
    set_monitor_flag(&mut store, &root.0, SCOPE, true, false).unwrap();
    let flags = |store: &ProjectStore| {
        store
            .conn
            .query_row(
                "SELECT auto_check,next_check_at FROM project_sources",
                [],
                |row| Ok((row.get::<_, i64>(0)?, row.get::<_, String>(1)?)),
            )
            .unwrap()
    };
    assert_eq!(flags(&store), (0, "2026-08-25T00:00:00Z".into()));
    assert!(set_monitor_flag(&mut store, &root.0, SCOPE, true, false).is_err());
    store
        .conn
        .execute("INSERT INTO project_source_catalog_links VALUES(2)", [])
        .unwrap();
    assert!(set_monitor_flag(&mut store, &root.0, SCOPE, false, true).is_err());
    store
        .conn
        .execute("DELETE FROM project_source_catalog_links", [])
        .unwrap();
    store
        .conn
        .execute("UPDATE project_sources SET toc_count=2", [])
        .unwrap();
    assert!(set_monitor_flag(&mut store, &root.0, SCOPE, false, true).is_err());
    assert_eq!(flags(&store), (0, "2026-08-25T00:00:00Z".into()));
    store
        .conn
        .execute("UPDATE project_sources SET toc_count=1", [])
        .unwrap();
    set_monitor_flag(&mut store, &root.0, SCOPE, false, true).unwrap();
    assert_eq!(flags(&store), (1, String::new()));
    preserved(&root, &store);
}
