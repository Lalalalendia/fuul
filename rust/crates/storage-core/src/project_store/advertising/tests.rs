use super::AdSettingsPatch;
use crate::project_store::ProjectStore;
use rusqlite::Connection;
use serde_json::json;

fn fixture() -> ProjectStore {
    let conn = Connection::open_in_memory().unwrap();
    conn.execute_batch(r#"
        CREATE TABLE rulate_accounts(id INTEGER PRIMARY KEY,site_user_id INTEGER,ads_pool_mode TEXT,
            ads_new_min_book_id INTEGER,ads_settings_revision INTEGER,updated_at TEXT);
        CREATE TABLE projects(id INTEGER PRIMARY KEY,account_id INTEGER,rulate_book_id INTEGER,rulate_url TEXT,
            title_ru TEXT,cover_url TEXT,ads_excluded INTEGER,ad_title TEXT,ads_is_new INTEGER,ads_new_excluded INTEGER,updated_at TEXT);
        CREATE TABLE rulate_chapters(project_id INTEGER,rulate_chapter_id INTEGER,toc_order INTEGER,
            chapter_number INTEGER,chapter_title TEXT,chapter_url TEXT,is_paid INTEGER,is_delayed INTEGER);
        CREATE TABLE chapter_ads(id INTEGER PRIMARY KEY,owner_project_id INTEGER,rulate_chapter_id INTEGER,
            chapter_url TEXT,ad_html TEXT DEFAULT '',needs_regen INTEGER,last_action TEXT DEFAULT '',
            last_error TEXT DEFAULT '',updated_at TEXT DEFAULT '',UNIQUE(owner_project_id,rulate_chapter_id));
        CREATE TABLE chapter_ad_projects(chapter_ad_id INTEGER,advertised_project_id INTEGER,position INTEGER);
        INSERT INTO rulate_accounts VALUES(1,111,'all',0,0,''),(2,222,'all',0,0,'');
        INSERT INTO projects VALUES
            (1,1,100,'https://tl.rulate.ru/book/100','Owner','/i/book/1/2/1.jpg',0,'',0,0,''),
            (2,1,200,'https://tl.rulate.ru/book/200','First','/i/book/1/2/2.jpg',0,'',0,0,''),
            (3,1,300,'https://tl.rulate.ru/book/300','Second','/i/book/1/2/3.jpg',0,'',1,0,''),
            (4,2,400,'https://tl.rulate.ru/book/400','Other','/i/book/1/2/4.jpg',0,'',0,0,'');
        INSERT INTO rulate_chapters VALUES
            (1,45,1,900,'Глава 900','https://tl.rulate.ru/book/100/45',0,0),
            (1,46,2,1,'Глава 1','https://tl.rulate.ru/book/100/46',1,0);
    "#).unwrap();
    ProjectStore { conn }
}
#[test]
fn old_mapping_survives_unknown_result_and_blocks_retry() {
    let mut store = fixture();
    let task = store.plan_chapter_ad(1, 1, 45).unwrap();
    assert_eq!(task.chosen().len(), 2);
    store.begin_ad_write(&task).unwrap();
    let id = store.record_verified_ad(&task, "create").unwrap();
    let next = store.plan_chapter_ad(1, 1, 45).unwrap();
    store.begin_ad_write(&next).unwrap();
    let retry = store.plan_chapter_ad(1, 1, 45).unwrap();
    assert!(store.begin_ad_write(&retry).is_err());
    let saved: String = store
        .conn
        .query_row("SELECT ad_html FROM chapter_ads WHERE id=?", [id], |r| {
            r.get(0)
        })
        .unwrap();
    assert_eq!(saved, task.html());
    assert_eq!(store.ad_counts(1).unwrap()["pending_regen"], 1);
    assert_eq!(store.ad_counts(2).unwrap()["usage_count"], 1);
}
#[test]
fn stale_pool_snapshot_retains_verified_mapping_but_marks_regeneration() {
    let mut store = fixture();
    let task = store.plan_chapter_ad(1, 1, 45).unwrap();
    store.begin_ad_write(&task).unwrap();
    store
        .save_ad_settings(
            1,
            &AdSettingsPatch {
                projects: vec![json!({"id":2,"ad_title":"Changed"})],
                ..Default::default()
            },
        )
        .unwrap();
    assert!(store.check_ad_task(&task).is_err());
    store.record_verified_ad(&task, "replace").unwrap();
    assert_eq!(store.ad_counts(1).unwrap()["pending_regen"], 1);
    assert_eq!(store.ad_counts(2).unwrap()["usage_count"], 1);
}
#[test]
fn manual_bulk_uses_toc_order_and_excludes_owner_and_other_account() {
    let store = fixture();
    let p = store.plan_bulk_ads(1, &[1], &[1, 2], "last").unwrap();
    assert_eq!(p.tasks[0].chapter(), 46);
    assert_eq!(p.tasks[0].chosen()[0]["id"], 2);
    assert!(store.plan_bulk_ads(1, &[1], &[4], "first").is_err());
    assert!(store.plan_bulk_ads(1, &[4], &[2], "first").is_err());
    assert_eq!(
        store.ad_targets(1, "free", &[]).unwrap()[0]["rulate_chapter_id"],
        45
    );
}
#[test]
fn settings_patch_rolls_back_if_a_book_is_outside_the_account() {
    let mut store = fixture();
    let before = store.account_ad_pool(1).unwrap();
    let p = AdSettingsPatch {
        mode: Some("new".into()),
        minimum: Some(250),
        projects: vec![
            json!({"id":2,"ad_title":"Changed"}),
            json!({"id":4,"ad_title":"Wrong"}),
        ],
    };
    assert!(store.save_ad_settings(1, &p).is_err());
    assert_eq!(store.account_ad_pool(1).unwrap(), before);
}

#[test]
fn post_publish_ad_journal_preserves_previous_mapping_and_uncertain_intent() {
    use super::AdOptions;
    let mut store = fixture();
    let options = AdOptions {
        free: true,
        paid: false,
    };
    let approved = store.review_publication_ads(1, 1, options).unwrap();
    assert_eq!(approved.candidates, 2);
    assert!(options.enabled(false));
    assert!(!options.enabled(true));
    assert!(store.mark_publication_ad_pending(2, 1, 45).is_err());
    store.mark_publication_ad_pending(1, 1, 45).unwrap();
    let task = store.plan_chapter_ad(1, 1, 45).unwrap();
    store.begin_ad_write(&task).unwrap();
    store.record_verified_ad(&task, "create").unwrap();
    let again = store.plan_chapter_ad(1, 1, 45).unwrap();
    store.begin_ad_write(&again).unwrap();
    store.mark_publication_ad_pending(1, 1, 45).unwrap();
    assert!(store.begin_ad_write(&again).is_err());
    assert_eq!(store.ad_counts(2).unwrap()["usage_count"], 1);
    let status: String = store
        .conn
        .query_row("SELECT last_error FROM chapter_ads", [], |row| row.get(0))
        .unwrap();
    assert_eq!(status, "AD_WRITE_UNCERTAIN");
    store
        .save_ad_settings(
            1,
            &AdSettingsPatch {
                projects: vec![json!({"id":2,"ads_excluded":true})],
                ..Default::default()
            },
        )
        .unwrap();
    assert_ne!(
        store.review_publication_ads(1, 1, options).unwrap(),
        approved
    );
}

#[test]
fn settings_review_is_account_local_and_rejects_stale_revision() {
    let mut store = fixture();
    let review = store.review_ad_settings(1).unwrap();
    assert_eq!(review["projects"].as_array().unwrap().len(), 3);
    let expected = review["fingerprint"].as_str().unwrap();
    let patch = AdSettingsPatch {
        mode: Some("new".into()),
        minimum: Some(250),
        ..Default::default()
    };
    assert!(store
        .save_reviewed_ad_settings(2, expected, &patch)
        .is_err());
    store
        .save_reviewed_ad_settings(1, expected, &patch)
        .unwrap();
    assert!(store
        .save_reviewed_ad_settings(1, expected, &patch)
        .is_err());
    assert_eq!(
        store.account_ad_settings(2).unwrap()["ads_pool_mode"],
        "all"
    );
}
