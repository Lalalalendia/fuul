use super::TextObservation;
use crate::project_store::ProjectStore;
use rusqlite::Connection;
use serde_json::{json, Value};

fn fixture() -> ProjectStore {
    let conn = Connection::open_in_memory().unwrap();
    conn.execute_batch(r#"
        CREATE TABLE rulate_accounts(id INTEGER PRIMARY KEY,site_user_id INTEGER);
        CREATE TABLE projects(id INTEGER PRIMARY KEY,account_id INTEGER,rulate_book_id INTEGER,
            rulate_chapter_count INTEGER,cover_url TEXT,rulate_site_status TEXT,lifecycle_status TEXT,
            rulate_bookmark_count INTEGER,rulate_bookmark_checked_at TEXT,rulate_genres_json TEXT,
            rulate_tags_json TEXT,rulate_genres_seen INTEGER,rulate_tags_seen INTEGER,
            rulate_metadata_checked_at TEXT,updated_at TEXT);
        CREATE TABLE project_sources(id INTEGER PRIMARY KEY,project_id INTEGER);
        CREATE TABLE source_chapters(project_source_id INTEGER,chapter_index INTEGER,publish_status TEXT,
            publish_error TEXT,rulate_chapter_id INTEGER,published_at TEXT,updated_at TEXT);
        CREATE TABLE source_rulate_links(project_id INTEGER,project_source_id INTEGER,source_chapter_index INTEGER,rulate_chapter_id INTEGER);
        CREATE TABLE rulate_chapters(id INTEGER PRIMARY KEY,project_id INTEGER,toc_order INTEGER,rulate_chapter_id INTEGER,
            chapter_number INTEGER,chapter_title TEXT,chapter_url TEXT,is_paid INTEGER,is_delayed INTEGER,scheduled_at TEXT,
            scheduled_text TEXT,chapter_status TEXT,chapter_html TEXT DEFAULT '',text_len INTEGER DEFAULT 0,
            sync_status TEXT DEFAULT 'toc',last_error TEXT DEFAULT '',fetched_at TEXT DEFAULT '',updated_at TEXT DEFAULT '',
            UNIQUE(project_id,rulate_chapter_id));
        CREATE TABLE rulate_rescued_chapters(project_id INTEGER,rulate_chapter_id INTEGER,toc_order INTEGER,
            chapter_number INTEGER,chapter_title TEXT,chapter_url TEXT,is_paid INTEGER,is_delayed INTEGER,
            chapter_html TEXT,text_len INTEGER,sync_status TEXT,fetched_at TEXT,rescued_at TEXT DEFAULT '',
            UNIQUE(project_id,rulate_chapter_id));
        CREATE TABLE chapter_ads(id INTEGER PRIMARY KEY,owner_project_id INTEGER,rulate_chapter_id INTEGER,needs_regen INTEGER,updated_at TEXT);
        CREATE TABLE chapter_ad_projects(chapter_ad_id INTEGER,advertised_project_id INTEGER);
        CREATE TABLE project_runtime_summary(project_id INTEGER PRIMARY KEY,delayed_until TEXT,delayed_chapter_count INTEGER,
            rulate_local_total_count INTEGER,rulate_synced_chapter_count INTEGER,summary_version INTEGER,updated_at TEXT);
        INSERT INTO rulate_accounts VALUES(1,111);
        INSERT INTO projects VALUES(2,1,333,2,'','','active',0,'','[]','[]',0,0,'','');
        INSERT INTO project_sources VALUES(3,2);
        INSERT INTO source_chapters VALUES(3,1,'published','',45,'old','');
        INSERT INTO source_chapters VALUES(3,2,'publishing','RULATE_CREATE_UNCERTAIN',0,'','');
        INSERT INTO source_rulate_links VALUES(2,3,1,45);
        INSERT INTO rulate_chapters VALUES(1,2,1,45,1,'Old','https://tl.rulate.ru/book/333/45',
            0,0,'','','3','<p>Cached body</p>',18,'synced','','','');
        INSERT INTO rulate_chapters VALUES(2,2,2,46,2,'Second','https://tl.rulate.ru/book/333/46',
            1,1,'2027-01-01T10:00','later','3','<p>Older text</p>',17,'error','old error','','');
    "#).unwrap();
    ProjectStore { conn }
}

fn row(id: i64, order: i64) -> Value {
    json!({"rulate_chapter_id":id,"toc_order":order,"chapter_number":2,"chapter_title":"Глава 2",
        "chapter_url":format!("https://tl.rulate.ru/book/333/{id}"),"is_paid":true,"is_delayed":true,
        "scheduled_at":"2027-01-01T10:00","scheduled_text":"later","chapter_status":"3"})
}
fn snapshot(chapters: Vec<Value>) -> Value {
    json!({"chapters":chapters,"cover_url":"","site_status":"","lifecycle_status":null,
        "bookmark_count":null,"genres":null,"tags":null})
}
#[test]
fn incomplete_or_unapproved_shrink_cannot_erase_local_history() {
    let mut store = fixture();
    let scope = store.sync_scope(2, 1).unwrap();
    assert!(store
        .apply_rulate_snapshot(&scope, &snapshot(vec![]), true)
        .is_err());
    let partial = snapshot(vec![row(46, 1)]);
    assert!(store
        .apply_rulate_snapshot(&scope, &partial, false)
        .is_err());
    assert_eq!(store.rulate_sync_counts(2).unwrap()["total"], 2);
    let result = store.apply_rulate_snapshot(&scope, &partial, true).unwrap();
    assert_eq!(result["removed"], json!([45]));
    assert_eq!(result["released"], 1);
    let saved: String = store
        .conn
        .query_row(
            "SELECT chapter_html FROM rulate_rescued_chapters WHERE rulate_chapter_id=45",
            [],
            |r| r.get(0),
        )
        .unwrap();
    assert_eq!(saved, "<p>Cached body</p>");
    let journal: String = store
        .conn
        .query_row(
            "SELECT publish_error FROM source_chapters WHERE chapter_index=2",
            [],
            |r| r.get(0),
        )
        .unwrap();
    assert_eq!(journal, "RULATE_CREATE_UNCERTAIN");
    assert!(store.apply_rulate_snapshot(&scope, &partial, true).is_err());
}
#[test]
fn failed_text_keeps_old_body_and_stale_observation_is_rejected() {
    let mut store = fixture();
    let scope = store.sync_scope(2, 1).unwrap();
    let target = store.rulate_text_targets(&scope).unwrap().remove(0);
    assert_eq!(target.id(), 46);
    store
        .apply_rulate_text_batch(
            &scope,
            &[TextObservation::Failed(target.clone(), "read error".into())],
        )
        .unwrap();
    let html: String = store
        .conn
        .query_row(
            "SELECT chapter_html FROM rulate_chapters WHERE rulate_chapter_id=46",
            [],
            |r| r.get(0),
        )
        .unwrap();
    assert_eq!(html, "<p>Older text</p>");
    assert!(store
        .apply_rulate_text_batch(
            &scope,
            &[TextObservation::Saved(target, "<p>New text</p>".into())]
        )
        .is_err());
    let fresh = store.rulate_text_targets(&scope).unwrap().remove(0);
    assert!(store
        .apply_rulate_text_batch(&scope, &[TextObservation::Saved(fresh.clone(), "a".into())])
        .is_err());
    store
        .apply_rulate_text_batch(
            &scope,
            &[TextObservation::Saved(fresh, "<p>New text</p>".into())],
        )
        .unwrap();
    assert!(store.rulate_text_targets(&scope).unwrap().is_empty());
}
