use super::{account_projects, accounts, unassigned_project_count};
use rusqlite::Connection;
use serde_json::json;
use std::{
    fs,
    path::PathBuf,
    sync::atomic::{AtomicU64, Ordering},
};

struct Fixture(PathBuf);
impl Fixture {
    fn new() -> Self {
        static NEXT: AtomicU64 = AtomicU64::new(0);
        let path = std::env::temp_dir().join(format!(
            "fuul-desktop-rows-{}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&path).unwrap();
        Self(path)
    }
}
impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

#[test]
fn scoped_projection_preserves_counts_source_ranking_and_unknown_bookmarks() {
    let f = Fixture::new();
    let db = f.0.join("projects.sqlite3");
    let conn = Connection::open(&db).unwrap();
    conn.execute_batch(r#"
        CREATE TABLE rulate_accounts(id INTEGER PRIMARY KEY,login TEXT,site_user_id INTEGER,auth_status TEXT,last_auth TEXT,private_token TEXT);
        INSERT INTO rulate_accounts VALUES(1,'first',101,'authorized','2031-02-01 12:00:00','private'),(2,'second',102,'new','','private');
        CREATE TABLE projects(
            id INTEGER PRIMARY KEY,rulate_book_id INTEGER,rulate_url TEXT DEFAULT '',title_ru TEXT,
            rulate_chapter_count INTEGER DEFAULT 0,stage TEXT DEFAULT '',status TEXT DEFAULT '',
            lifecycle_status TEXT DEFAULT 'active',rulate_site_status TEXT DEFAULT '',last_error TEXT DEFAULT '',
            created_at TEXT DEFAULT '',updated_at TEXT DEFAULT '',account_id INTEGER,cover_url TEXT DEFAULT '',
            rulate_registered_at TEXT DEFAULT '',ads_excluded INTEGER DEFAULT 0,ad_title TEXT DEFAULT '',
            ads_is_new INTEGER DEFAULT 0,ads_new_excluded INTEGER DEFAULT 0,rulate_bookmark_count INTEGER,
            rulate_bookmark_checked_at TEXT DEFAULT '',is_pinned INTEGER DEFAULT 0);
        INSERT INTO projects(id,rulate_book_id,title_ru,rulate_chapter_count,account_id,rulate_bookmark_count)
            VALUES(1,101,'First',7,1,NULL),(2,102,'Second',0,2,0),(3,103,'Legacy',2,0,3);
        CREATE TABLE project_sources(id INTEGER PRIMARY KEY,project_id INTEGER,toc_count INTEGER,source_url TEXT,domain TEXT,is_primary INTEGER);
        INSERT INTO project_sources VALUES(1,1,3,'short','short.test',1),(2,1,10,'long','long.test',0),(3,2,20,'other','other.test',1);
        CREATE TABLE source_chapters(project_source_id INTEGER,chapter_index INTEGER,translation_status TEXT,translated_text_len INTEGER,translated_text TEXT);
        INSERT INTO source_chapters VALUES(2,1,'edited',3,'secret-body'),(2,2,'translated',3,'secret-body'),
            (2,3,'stale',3,'secret-body'),(2,4,'translated',0,''),(2,11,'edited',3,'secret-body'),
            (1,1,'edited',3,'secret-body'),(3,1,'edited',3,'other-body');
        CREATE TABLE rulate_source_discovery(project_id INTEGER PRIMARY KEY,source_url TEXT,source_domain TEXT,scan_status TEXT);
        INSERT INTO rulate_source_discovery VALUES(1,'discovered','discovered.test','found');
        CREATE TABLE project_runtime_summary(project_id INTEGER PRIMARY KEY,rulate_local_total_count INTEGER,rulate_synced_chapter_count INTEGER,
            delayed_until TEXT,delayed_chapter_count INTEGER);
        INSERT INTO project_runtime_summary VALUES(1,6,5,'2031-02-01T12:00',2);
    "#).unwrap();
    drop(conn);
    let before = fs::read(&db).unwrap();
    let rows = account_projects(&db, 1).unwrap();
    assert_eq!(rows.len(), 1);
    let row = &rows[0];
    assert_eq!(row["id"], 1);
    assert_eq!(row["rulate_chapter_count"], 7);
    assert_eq!(row["rulate_synced_chapter_count"], 5);
    assert_eq!(row["source_chapter_count"], 10);
    assert_eq!(row["translated_chapter_count"], 2);
    assert_eq!(row["source_domain_display"], "discovered.test");
    assert_eq!(row["delayed_chapter_count"], 2);
    assert_eq!(row["rulate_bookmark_count"], json!(null));
    assert!(!row.to_string().contains("secret-body"));
    assert_eq!(
        account_projects(&db, 2).unwrap()[0]["rulate_bookmark_count"],
        0
    );
    assert_eq!(account_projects(&db, 0).unwrap()[0]["id"], 3);
    assert!(account_projects(&db, 999).unwrap().is_empty());
    assert!(account_projects(&db, -1).is_err());
    let owners = accounts(&db).unwrap();
    assert_eq!(owners.len(), 2);
    assert_eq!(owners[0]["project_count"], 1);
    assert_eq!(owners[0]["auth_status"], "authorized");
    assert_eq!(owners[0]["last_auth"], "2031-02-01 12:00:00");
    assert_eq!(owners[1]["auth_status"], "new");
    assert_eq!(unassigned_project_count(&db).unwrap(), 1);
    assert!(owners[0].get("private_token").is_none());
    assert_eq!(fs::read(&db).unwrap(), before);
}

#[test]
fn missing_or_incompatible_database_is_never_created_or_migrated() {
    let f = Fixture::new();
    let db = f.0.join("missing.sqlite3");
    assert!(account_projects(&db, 1).is_err());
    assert!(accounts(&db).is_err());
    assert!(!db.exists());
    let conn = Connection::open(&db).unwrap();
    conn.execute_batch("CREATE TABLE unrelated(id INTEGER PRIMARY KEY)")
        .unwrap();
    drop(conn);
    let before = fs::read(&db).unwrap();
    assert!(account_projects(&db, 1).is_err());
    assert_eq!(fs::read(&db).unwrap(), before);
}
