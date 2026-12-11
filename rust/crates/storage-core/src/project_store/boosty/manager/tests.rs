//! Transaction and race-boundary tests on the original manager table shapes.
use super::ExternalPost;
use crate::project_store::ProjectStore;
use rusqlite::Connection;

const URL1: &str = "https://boosty.to/owner/posts/abcdef1234";
const URL2: &str = "https://boosty.to/owner/posts/abcdef5678";

fn fixture() -> ProjectStore {
    let conn = Connection::open_in_memory().unwrap();
    conn.execute_batch(r#"
        PRAGMA foreign_keys=ON;
        CREATE TABLE projects(id INTEGER PRIMARY KEY);
        INSERT INTO projects VALUES(1),(2);
        CREATE TABLE boosty_accounts(id INTEGER PRIMARY KEY,creator_slug TEXT);
        INSERT INTO boosty_accounts VALUES(1,'owner'),(2,'other');
        CREATE TABLE boosty_subscription_levels(id INTEGER PRIMARY KEY,name TEXT,account_id INTEGER,active INTEGER);
        INSERT INTO boosty_subscription_levels VALUES
            (1,'Базовый',1,1),(2,'Другой',2,1),(3,'Неактивный',1,0),(4,'',1,1);
        CREATE TABLE boosty_posts(id INTEGER PRIMARY KEY,project_id INTEGER,account_id INTEGER,part_number INTEGER,
          title TEXT,first_chapter_index INTEGER,last_chapter_index INTEGER,body_text TEXT,char_count INTEGER,
          scheduled_at TEXT,access_mode TEXT,subscription_level_id INTEGER,status TEXT,remote_url TEXT DEFAULT '',
          last_error TEXT DEFAULT '',retry_count INTEGER DEFAULT 0,confirmation_method TEXT DEFAULT '',
          confirmed_at TEXT DEFAULT '',updated_at TEXT DEFAULT '');
        CREATE TABLE boosty_post_chapters(boosty_post_id INTEGER REFERENCES boosty_posts(id) ON DELETE CASCADE,chapter_index INTEGER);
        CREATE TABLE boosty_publish_events(id INTEGER PRIMARY KEY,boosty_post_id INTEGER REFERENCES boosty_posts(id) ON DELETE CASCADE,
          event TEXT,details TEXT DEFAULT '',remote_url TEXT DEFAULT '');
        CREATE TABLE boosty_external_posts(id INTEGER PRIMARY KEY,project_id INTEGER,creator_slug TEXT,title TEXT,
          part_number INTEGER,first_chapter_index INTEGER,last_chapter_index INTEGER,remote_url TEXT UNIQUE,
          confirmation_status TEXT,publication_state TEXT,scheduled_at TEXT,notes TEXT,confirmed_at TEXT,updated_at TEXT DEFAULT '');
        INSERT INTO boosty_posts(id,project_id,account_id,part_number,title,first_chapter_index,last_chapter_index,
          body_text,char_count,scheduled_at,access_mode,status)
          VALUES(1,1,1,1,'Книга(1)',1,2,'Текст',5,'2031-01-01T12:00','public','ready'),
                (2,1,1,2,'Книга(2)',3,4,'Текст',5,'2031-01-02T12:00','public','uploading'),
                (3,1,1,3,'Книга(3)',5,6,'Текст',5,'2031-01-03T12:00','public','ready');
        INSERT INTO boosty_post_chapters VALUES(1,1),(1,2),(2,3),(2,4),(3,5),(3,6);
        INSERT INTO boosty_publish_events(boosty_post_id,event) VALUES(1,'planned'),(2,'uploading'),(3,'planned'),(3,'uploading');
    "#).unwrap();
    ProjectStore { conn }
}

fn external(url: &str) -> ExternalPost<'_> {
    ExternalPost {
        project: 1,
        creator: "owner",
        url,
        title: "Книга(4)",
        part: 4,
        first: 7,
        last: 8,
        confirmed: false,
        state: "published",
        scheduled_at: "",
        notes: "",
    }
}

#[test]
fn manual_link_requires_owner_confirmation_and_no_active_upload() {
    let mut store = fixture();
    assert!(store.link_boosty_post(2, URL1, true, "published").is_err());
    assert!(store
        .link_boosty_post(
            1,
            "https://boosty.to/other/posts/abcdef1234",
            true,
            "published"
        )
        .is_err());
    store.link_boosty_post(1, URL1, false, "published").unwrap();
    assert_eq!(
        store.boosty_post_headers(1, None).unwrap()[0]["status"],
        "uncertain"
    );
    store.link_boosty_post(1, URL1, true, "scheduled").unwrap();
    let headers = store.boosty_post_headers(1, Some(1)).unwrap();
    assert_eq!(headers[0]["status"], "scheduled");
    assert_eq!(headers[0]["confirmation_method"], "manual");
    assert!(headers[0].get("body_text").is_none());
    assert!(store.link_boosty_post(1, URL2, false, "published").is_err());
    assert!(store.link_boosty_post(3, URL1, true, "published").is_err());
}

#[test]
fn historical_external_post_reserves_url_and_coverage_until_reviewed() {
    let mut store = fixture();
    let row = store.record_boosty_external_post(&external(URL1)).unwrap();
    let id = row["id"].as_i64().unwrap();
    assert_eq!(row["confirmation_status"], "linked");
    assert!(store.confirm_boosty_external_post(id, false).is_err());
    assert!(store.link_boosty_post(1, URL1, true, "published").is_err());
    assert!(store
        .record_boosty_external_post(&external("https://boosty.to/OWNER/posts/ABCDEF1234"))
        .is_err());
    let mut overlap = external(URL2);
    overlap.part = 5;
    overlap.first = 6;
    assert!(store.record_boosty_external_post(&overlap).is_err());
    overlap.first = 8;
    assert!(store.record_boosty_external_post(&overlap).is_err());
    store.confirm_boosty_external_post(id, true).unwrap();
    assert_eq!(
        store.boosty_external_posts(1, Some(1)).unwrap()[0]["confirmation_status"],
        "confirmed"
    );
    assert!(store.boosty_external_posts(1, Some(2)).unwrap().is_empty());
}

#[test]
fn reschedule_and_delete_are_local_and_preserve_attempted_journal() {
    let mut store = fixture();
    let now = "2031-01-01T00:00";
    assert!(store.reschedule_boosty_post(1, now, now).is_err());
    assert!(store
        .reschedule_boosty_post(2, "2031-01-04T12:00", now)
        .is_err());
    store
        .reschedule_boosty_post(1, "2031-01-04T12:00", now)
        .unwrap();
    assert_eq!(
        store.boosty_post_headers(1, None).unwrap()[0]["scheduled_at"],
        "2031-01-04T12:00"
    );
    assert!(store.delete_boosty_ready_post(2).is_err());
    assert!(store.delete_boosty_ready_post(3).is_err());
    store.delete_boosty_ready_post(1).unwrap();
    let count: i64 = store
        .conn
        .query_row(
            "SELECT COUNT(*) FROM boosty_post_chapters WHERE boosty_post_id=1",
            [],
            |r| r.get(0),
        )
        .unwrap();
    assert_eq!(count, 0);
    assert_eq!(store.boosty_post_headers(1, None).unwrap().len(), 2);
}

#[test]
fn explicit_queue_selection_is_ordered_and_rejects_mixed_scope() {
    let store = fixture();
    assert_eq!(
        store.select_boosty_queue(1, 1, &[3, 1]).unwrap(),
        vec![1, 3]
    );
    assert!(store.select_boosty_queue(1, 1, &[1, 2]).is_err());
    assert!(store.select_boosty_queue(1, 1, &[1, 1]).is_err());
    assert!(store.select_boosty_queue(1, 1, &[1, 999]).is_err());
    assert!(store.select_boosty_queue(2, 1, &[1]).is_err());
    assert!(store.select_boosty_queue(1, 2, &[1]).is_err());
    assert!(store.select_boosty_queue(1, 1, &[]).is_err());
    assert!(store.select_boosty_queue(1, 1, &[-1]).is_err());
    store
        .conn
        .execute("UPDATE boosty_posts SET remote_url=? WHERE id=1", [URL1])
        .unwrap();
    assert!(store.select_boosty_queue(1, 1, &[1]).is_err());
}

#[test]
fn scoped_claim_rejects_wrong_project_before_any_journal_write() {
    let mut store = fixture();
    assert!(store.claim_boosty_post_for_project(1, 2, 1).is_err());
    assert!(store.claim_boosty_post_for_project(1, 1, 2).is_err());
    assert_eq!(store.boosty_post(1).unwrap()["status"], "ready");
    let count: i64 = store
        .conn
        .query_row(
            "SELECT COUNT(*) FROM boosty_publish_events WHERE boosty_post_id=1",
            [],
            |r| r.get(0),
        )
        .unwrap();
    assert_eq!(count, 1);
}

#[test]
fn entire_selected_queue_schedule_is_checked_without_claim_or_text_changes() {
    let store = fixture();
    let before = store.boosty_posts(1).unwrap();
    let now = "2031-01-01T11:58:59";
    assert_eq!(
        store.select_boosty_queue_at(1, 1, &[3, 1], now).unwrap(),
        vec![1, 3]
    );
    for bad in [
        "2031-01-01T11:59",
        "2031-01-01T12:00:15",
        "2031-02-30T12:00",
        "2031-01-03T12:00Z",
        "",
    ] {
        store
            .conn
            .execute("UPDATE boosty_posts SET scheduled_at=? WHERE id=3", [bad])
            .unwrap();
        assert!(store.select_boosty_queue_at(1, 1, &[1, 3], now).is_err());
        assert_eq!(
            store.select_boosty_queue_at(1, 1, &[1], now).unwrap(),
            vec![1]
        );
    }
    store
        .conn
        .execute(
            "UPDATE boosty_posts SET scheduled_at='2031-01-03T12:00' WHERE id=3",
            [],
        )
        .unwrap();
    assert!(store
        .select_boosty_queue_at(1, 1, &[1, 3], "2031-01-01T11:59:00")
        .is_err());
    assert_eq!(store.boosty_posts(1).unwrap(), before);
}

#[test]
fn one_time_access_rejected_before_claim_without_changing_manual_coverage() {
    let mut store = fixture();
    let now = "2031-01-01T11:58:59";
    for (mode, level) in [("once", None), ("subscribers_or_once", Some(1))] {
        store
            .conn
            .execute(
                "UPDATE boosty_posts SET access_mode=?,subscription_level_id=? WHERE id=3",
                rusqlite::params![mode, level],
            )
            .unwrap();
        let before = store.boosty_posts(1).unwrap();
        let error = store
            .select_boosty_queue_at(1, 1, &[1, 3], now)
            .unwrap_err();
        assert!(error.to_string().contains("one-time access"));
        assert!(store.claim_boosty_post_for_project(3, 1, 1).is_err());
        assert_eq!(store.boosty_posts(1).unwrap(), before);
        assert_eq!(store.select_boosty_queue(1, 1, &[3]).unwrap(), vec![3]);
        assert_eq!(
            store.select_boosty_queue_at(1, 1, &[1], now).unwrap(),
            vec![1]
        );
    }
    let count: i64 = store
        .conn
        .query_row("SELECT COUNT(*) FROM boosty_publish_events", [], |r| {
            r.get(0)
        })
        .unwrap();
    assert_eq!(count, 4);
    // Historical/manual confirmation is still possible.
    store.link_boosty_post(3, URL2, true, "published").unwrap();
    assert_eq!(store.boosty_post(3).unwrap()["status"], "published");
}

#[test]
fn entire_queue_access_preflight_rejects_bad_level_before_first_post() {
    let mut store = fixture();
    let now = "2031-01-01T11:58:59";
    for (mode, level) in [
        ("public", Some(1)),
        ("subscribers", None),
        ("subscribers", Some(2)),
        ("subscribers", Some(3)),
        ("subscribers", Some(4)),
        ("subscribers", Some(999)),
        ("unknown", None),
    ] {
        store
            .conn
            .execute(
                "UPDATE boosty_posts SET access_mode=?,subscription_level_id=? WHERE id=3",
                rusqlite::params![mode, level],
            )
            .unwrap();
        assert!(store.select_boosty_queue_at(1, 1, &[1, 3], now).is_err());
        assert_eq!(store.boosty_post(1).unwrap()["status"], "ready");
        assert_eq!(store.boosty_post(3).unwrap()["status"], "ready");
    }
    store
        .conn
        .execute(
            "UPDATE boosty_posts SET access_mode='subscribers',subscription_level_id=1 WHERE id=3",
            [],
        )
        .unwrap();
    assert_eq!(
        store.select_boosty_queue_at(1, 1, &[3, 1], now).unwrap(),
        vec![1, 3]
    );
    let claim = store.claim_boosty_post_for_project(3, 1, 1).unwrap();
    assert_eq!(claim.row()["subscription_level_name"], "Базовый");
}
