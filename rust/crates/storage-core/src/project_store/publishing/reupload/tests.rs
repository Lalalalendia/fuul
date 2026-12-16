use super::{ReuploadPlan, ReuploadSelection};
use crate::project_store::ProjectStore;
use rusqlite::Connection;
use serde_json::Value;
use std::{fs, path::PathBuf};

fn fixture() -> ProjectStore {
    let conn = Connection::open_in_memory().unwrap();
    conn.execute_batch(r#"
        CREATE TABLE rulate_accounts(id INTEGER PRIMARY KEY,site_user_id INTEGER);
        CREATE TABLE projects(id INTEGER PRIMARY KEY,rulate_book_id INTEGER,rulate_url TEXT,
            account_id INTEGER,rulate_chapter_count INTEGER,updated_at TEXT);
        CREATE TABLE project_sources(id INTEGER PRIMARY KEY,project_id INTEGER);
        CREATE TABLE source_chapters(project_source_id INTEGER,chapter_index INTEGER,chapter_title TEXT,
            translated_text TEXT,translated_html TEXT,translation_status TEXT,publish_status TEXT,
            publish_error TEXT,published_at TEXT,rulate_chapter_id INTEGER,updated_at TEXT);
        CREATE TABLE source_rulate_links(project_id INTEGER,project_source_id INTEGER,
            source_chapter_index INTEGER,rulate_chapter_id INTEGER);
        CREATE TABLE rulate_chapters(id INTEGER PRIMARY KEY,project_id INTEGER,toc_order INTEGER,
            rulate_chapter_id INTEGER,chapter_number INTEGER,chapter_title TEXT,chapter_url TEXT,
            is_paid INTEGER,is_delayed INTEGER,scheduled_at TEXT,scheduled_text TEXT,chapter_status TEXT,
            chapter_html TEXT,text_len INTEGER,sync_status TEXT,last_error TEXT,fetched_at TEXT,updated_at TEXT);
        CREATE TABLE chapter_ads(owner_project_id INTEGER,rulate_chapter_id INTEGER,needs_regen INTEGER,
            last_error TEXT,updated_at TEXT);
        CREATE TABLE project_runtime_summary(project_id INTEGER PRIMARY KEY,delayed_until TEXT,
            delayed_chapter_count INTEGER,rulate_local_total_count INTEGER,rulate_synced_chapter_count INTEGER,
            summary_version INTEGER,updated_at TEXT);
        INSERT INTO rulate_accounts VALUES(1,111);
        INSERT INTO projects VALUES(2,333,'https://tl.rulate.ru/book/333',1,1,'');
        INSERT INTO project_sources VALUES(3,2);
        INSERT INTO rulate_chapters VALUES(1,2,1,45,1,'Old','https://tl.rulate.ru/book/333/45',
            1,1,'2027-01-01','tomorrow','3','<p>Old body</p>',15,'synced','','','');
        INSERT INTO source_chapters VALUES(3,1,'Chapter 1','Глава 1
Новая часть','<h1>Глава 1</h1><p>Новая часть</p>',
            'translated','failed','old error','',45,'');
        INSERT INTO source_chapters VALUES(3,2,'Chapter 2','Вторая часть','<p>Вторая часть</p>',
            'translated','','','',0,'');
        INSERT INTO source_rulate_links VALUES(2,3,1,45);
        INSERT INTO source_rulate_links VALUES(2,3,2,45);
        INSERT INTO chapter_ads VALUES(2,45,0,'','');
    "#).unwrap();
    ProjectStore { conn }
}

fn linked(store: &ProjectStore) -> ReuploadPlan {
    store
        .plan_reupload(2, 1, &[ReuploadSelection::Linked { remote_id: 45 }])
        .unwrap()
}

fn file(store: &ProjectStore) -> ReuploadPlan {
    store
        .plan_reupload(
            2,
            1,
            &[ReuploadSelection::File {
                remote_id: 45,
                title: "Глава 77".into(),
                html: "<p>Файловая замена</p>".into(),
            }],
        )
        .unwrap()
}

#[test]
fn linked_reupload_preserves_settings_and_settles_all_selected_parts() {
    let mut store = fixture();
    let plan = linked(&store);
    let item = &plan.items()[0];
    assert_eq!(item.title(), "Глава 1");
    assert_eq!(item.html(), "<p>Новая часть</p>\n\n<p>Вторая часть</p>");
    store.record_verified_reupload(&plan, item).unwrap();
    let row = &store.published_toc(2).unwrap()[0];
    assert_eq!(row["rulate_chapter_id"], 45);
    assert_eq!(row["is_paid"], 1);
    assert_eq!(row["is_delayed"], 1);
    assert_eq!(row["scheduled_at"], "2027-01-01");
    assert_eq!(row["chapter_status"], "3");
    assert_eq!(row["chapter_html"], item.html());
    assert_eq!(
        store.get_chapter(3, 1).unwrap()["publish_status"],
        "published"
    );
    assert_eq!(
        store.get_chapter(3, 2).unwrap()["publish_status"],
        "published"
    );
    assert_eq!(
        store
            .conn
            .query_row("SELECT needs_regen FROM chapter_ads", [], |r| r
                .get::<_, i64>(0))
            .unwrap(),
        1
    );
    assert!(store.record_verified_reupload(&plan, item).is_err());
}

#[test]
fn file_replacement_does_not_change_source_rows_or_accept_stale_identity() {
    let mut store = fixture();
    let before = store.list_chapters(3).unwrap();
    let plan = file(&store);
    store
        .record_verified_reupload(&plan, &plan.items()[0])
        .unwrap();
    assert_eq!(store.list_chapters(3).unwrap(), before);
    assert_eq!(store.published_toc(2).unwrap()[0]["chapter_number"], 77);
    let stale = file(&store);
    store
        .conn
        .execute(
            "UPDATE rulate_chapters SET chapter_url='https://tl.rulate.ru/book/999/45'",
            [],
        )
        .unwrap();
    assert!(store.check_reupload(&stale, &stale.items()[0]).is_err());
    assert!(store
        .plan_reupload(2, 1, &[ReuploadSelection::Linked { remote_id: 45 }])
        .is_err());
}

struct Backup(PathBuf);
impl Backup {
    fn new() -> Self {
        Self(std::env::temp_dir().join(
            format!("fuul-reupload-{}-{}.json",std::process::id(),
            std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos()),
        ))
    }
}
impl Drop for Backup {
    fn drop(&mut self) {
        let _ = fs::remove_file(&self.0);
    }
}

#[test]
fn backup_is_non_overwriting_and_missing_old_body_requires_explicit_approval() {
    let store = fixture();
    let backup = Backup::new();
    let plan = file(&store);
    store.backup_reupload(&plan, &backup.0, false).unwrap();
    let bytes = fs::read(&backup.0).unwrap();
    let record: Value = serde_json::from_slice(&bytes).unwrap();
    assert_eq!(record["chapters"][0]["old_html"], "<p>Old body</p>");
    assert_eq!(record["chapters"][0]["old_body_available"], true);
    assert!(store.backup_reupload(&plan, &backup.0, false).is_err());
    assert_eq!(fs::read(&backup.0).unwrap(), bytes);
    store
        .conn
        .execute("UPDATE rulate_chapters SET chapter_html=''", [])
        .unwrap();
    let missing = file(&store);
    let second = Backup::new();
    assert!(store.backup_reupload(&missing, &second.0, false).is_err());
    assert!(!second.0.exists());
    store.backup_reupload(&missing, &second.0, true).unwrap();
    let record: Value = serde_json::from_slice(&fs::read(&second.0).unwrap()).unwrap();
    assert_eq!(record["chapters"][0]["old_body_available"], false);
}

#[test]
fn replacement_intent_survives_interruption_and_blocks_a_fresh_plan() {
    let mut store = fixture();
    let plan = file(&store);
    let item = &plan.items()[0];
    store.begin_reupload(&plan, item).unwrap();
    assert!(store.begin_reupload(&plan, item).is_err());
    assert!(store
        .plan_reupload(2, 1, &[ReuploadSelection::Linked { remote_id: 45 }])
        .is_err());
    assert_eq!(
        store.published_toc(2).unwrap()[0]["chapter_html"],
        "<p>Old body</p>"
    );
    store.check_reupload(&plan, item).unwrap();
    store.record_verified_reupload(&plan, item).unwrap();
    assert_eq!(store.published_toc(2).unwrap()[0]["last_error"], "");
}
