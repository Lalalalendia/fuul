use super::BoostyProjectSettings;
use crate::project_store::ProjectStore;
use rusqlite::Connection;

fn fixture() -> ProjectStore {
    let conn = Connection::open_in_memory().unwrap();
    conn.execute_batch(r#"
        PRAGMA foreign_keys=ON;
        CREATE TABLE projects(id INTEGER PRIMARY KEY,title_ru TEXT,rulate_book_id INTEGER,account_id INTEGER);
        CREATE TABLE boosty_accounts(id INTEGER PRIMARY KEY);
        CREATE TABLE boosty_subscription_levels(id INTEGER PRIMARY KEY,account_id INTEGER,active INTEGER,name TEXT,price_text TEXT);
        CREATE TABLE boosty_project_settings(
            project_id INTEGER PRIMARY KEY REFERENCES projects(id),account_id INTEGER REFERENCES boosty_accounts(id),
            start_chapter_index INTEGER DEFAULT 1,first_part_number INTEGER DEFAULT 1,char_limit INTEGER DEFAULT 90000,
            access_mode TEXT DEFAULT 'subscribers',subscription_level_id INTEGER REFERENCES boosty_subscription_levels(id),
            first_publish_at TEXT DEFAULT '',interval_days INTEGER DEFAULT 1,enabled INTEGER DEFAULT 1,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,updated_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE project_sources(id INTEGER PRIMARY KEY,project_id INTEGER,is_primary INTEGER,toc_count INTEGER);
        CREATE TABLE source_chapters(project_source_id INTEGER,chapter_index INTEGER,chapter_title TEXT,
            translated_html TEXT,translated_text TEXT,translated_text_len INTEGER,translation_status TEXT);
        CREATE TABLE rulate_chapters(id INTEGER PRIMARY KEY,project_id INTEGER,rulate_chapter_id INTEGER,
            chapter_number INTEGER,toc_order INTEGER,chapter_title TEXT,chapter_html TEXT,text_len INTEGER);
        CREATE TABLE boosty_posts(id INTEGER PRIMARY KEY,project_id INTEGER,account_id INTEGER);
        INSERT INTO projects VALUES(1,'Книга',101,10),(2,'Другая',102,20);
        INSERT INTO boosty_accounts VALUES(1),(2);
        INSERT INTO boosty_subscription_levels VALUES
            (1,1,1,'Базовый','100 ₽'),(2,2,1,'Другой','200 ₽'),(3,1,0,'Старый','50 ₽');
        INSERT INTO project_sources VALUES(1,1,1,2);
        INSERT INTO source_chapters VALUES
            (1,301,'Глава 301','<p>Первый.</p>','Первый.',7,'edited'),
            (1,302,'Глава 302','<p>Второй.</p>','Второй.',7,'edited');
        INSERT INTO boosty_posts VALUES(1,1,1);
    "#).unwrap();
    ProjectStore { conn }
}

fn input() -> BoostyProjectSettings {
    BoostyProjectSettings {
        project_id: 1,
        account_id: 1,
        start_chapter_index: 301,
        first_part_number: 17,
        char_limit: 90_000,
        access_mode: "subscribers".into(),
        subscription_level_id: Some(1),
        first_publish_at: "2031-02-01T18:05:42".into(),
        interval_days: 2,
        enabled: false,
    }
}

#[test]
fn settings_round_trip_and_default_change_preserve_existing_queue() {
    let mut store = fixture();
    assert!(store.boosty_project_settings(1).unwrap().is_null());
    let saved = store.save_boosty_project_settings(&input()).unwrap();
    assert_eq!(saved["first_publish_at"], "2031-02-01T18:05");
    assert_eq!(saved["subscription_level_name"], "Базовый");
    assert_eq!(saved["subscription_level_price"], "100 ₽");
    assert_eq!(saved["enabled"], 0);
    assert_eq!(store.boosty_project_settings(1).unwrap(), saved);
    store.assign_boosty_book_account(1, 2).unwrap();
    let changed = store.boosty_project_settings(1).unwrap();
    assert_eq!(changed["account_id"], 2);
    assert!(changed["subscription_level_id"].is_null());
    assert_eq!(changed["first_part_number"], 17);
    assert_eq!(changed["enabled"], 0);
    let account: i64 = store
        .conn
        .query_row("SELECT account_id FROM boosty_posts WHERE id=1", [], |r| {
            r.get(0)
        })
        .unwrap();
    assert_eq!(account, 1);
}

#[test]
fn shared_creators_do_not_lock_rulate_books() {
    let mut store = fixture();
    store.assign_boosty_book_account(1, 1).unwrap();
    store.assign_boosty_book_account(2, 1).unwrap();
    assert_eq!(store.boosty_eligible_books(1).unwrap().len(), 2);
    assert_eq!(store.boosty_eligible_books(2).unwrap().len(), 2);
    assert!(store.boosty_eligible_books(999).unwrap().is_empty());
    assert!(store.require_boosty_book_account(1, 2).is_ok());
    assert!(store.require_boosty_book_account(2, 2).is_ok());
    assert!(store.assign_boosty_book_account(999, 1).is_err());
    assert!(store.assign_boosty_book_account(1, 999).is_err());
}

#[test]
fn invalid_preferences_leave_prior_settings_unchanged() {
    let mut store = fixture();
    let good = input();
    let old = store.save_boosty_project_settings(&good).unwrap();
    for bad in [
        BoostyProjectSettings {
            start_chapter_index: 0,
            ..good.clone()
        },
        BoostyProjectSettings {
            char_limit: 0,
            ..good.clone()
        },
        BoostyProjectSettings {
            interval_days: -1,
            ..good.clone()
        },
        BoostyProjectSettings {
            first_publish_at: "2031-02-30T12:00".into(),
            ..good.clone()
        },
        BoostyProjectSettings {
            first_publish_at: "2031-02-01T12:00Z".into(),
            ..good.clone()
        },
        BoostyProjectSettings {
            access_mode: "unknown".into(),
            ..good.clone()
        },
        BoostyProjectSettings {
            subscription_level_id: Some(2),
            ..good.clone()
        },
        BoostyProjectSettings {
            account_id: 999,
            ..good.clone()
        },
    ] {
        assert!(store.save_boosty_project_settings(&bad).is_err());
        assert_eq!(store.boosty_project_settings(1).unwrap(), old);
    }
}

#[test]
fn explicit_saved_preview_revalidates_level_and_never_mutates_queue() {
    let mut store = fixture();
    let mut prefs = input();
    prefs.subscription_level_id = Some(3);
    store.save_boosty_project_settings(&prefs).unwrap();
    assert!(store.preview_saved_boosty(1, Some(302), Some(1)).is_err());
    prefs.subscription_level_id = Some(1);
    let saved = store.save_boosty_project_settings(&prefs).unwrap();
    let posts = store.preview_saved_boosty(1, Some(302), Some(1)).unwrap();
    assert_eq!(posts.len(), 2);
    assert_eq!(posts[0].part_number, 17);
    assert_eq!(posts[0].first_chapter_index, 301);
    assert_eq!(posts[1].first_chapter_index, 302);
    assert_eq!(posts[1].scheduled_at, "2031-02-03T18:05");
    assert_eq!(store.boosty_project_settings(1).unwrap(), saved);
    assert_eq!(
        store
            .conn
            .query_row("SELECT COUNT(*) FROM boosty_posts", [], |r| r
                .get::<_, i64>(0))
            .unwrap(),
        1
    );
}
