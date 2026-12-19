use super::{chapter_view, commit_web_in, prepare_source, web_item, ChapterIdentity};
use rusqlite::Connection;
use std::path::Path;

fn fixture() -> Connection {
    let conn = Connection::open_in_memory().unwrap();
    conn.execute_batch(
        r#"
        CREATE TABLE rulate_accounts(id INTEGER,login TEXT,site_user_id INTEGER);
        INSERT INTO rulate_accounts VALUES(1,'owner',123),(2,'other',456);
        CREATE TABLE projects(id INTEGER,account_id INTEGER,title_ru TEXT,rulate_url TEXT,
            rulate_chapter_count INTEGER,cover_url TEXT,lifecycle_status TEXT);
        INSERT INTO projects VALUES(1,1,'Book','',0,'','active');
        CREATE TABLE project_sources(id INTEGER,project_id INTEGER);
        INSERT INTO project_sources VALUES(1,1);
        CREATE TABLE source_chapters(
            id INTEGER PRIMARY KEY,project_source_id INTEGER,chapter_index INTEGER,
            chapter_title TEXT DEFAULT '',chapter_url TEXT DEFAULT '',
            source_text TEXT DEFAULT '',normalized_source_text TEXT DEFAULT '',
            edited_source_text TEXT DEFAULT '',edited_at TEXT DEFAULT '',
            normalization_status TEXT DEFAULT '',normalized_at TEXT DEFAULT '',
            parse_status TEXT DEFAULT 'saved',updated_at TEXT DEFAULT '',
            translated_html TEXT DEFAULT '',translated_text TEXT DEFAULT '',
            translated_text_len INTEGER DEFAULT 0,translation_status TEXT DEFAULT '',
            translation_error TEXT DEFAULT '',translation_source_hash TEXT DEFAULT '',
            translation_qc_json TEXT DEFAULT '{}',translation_quality_json TEXT DEFAULT '{}',
            translation_quality_status TEXT DEFAULT '',translation_revision_id INTEGER DEFAULT 0,
            translation_edited_at TEXT DEFAULT '',translated_at TEXT DEFAULT '',
            rulate_chapter_id INTEGER DEFAULT 0,publish_status TEXT DEFAULT '',
            published_at TEXT DEFAULT '');
        INSERT INTO source_chapters(id,project_source_id,chapter_index,chapter_title,source_text)
            VALUES(1,1,1,'First','original'),(2,1,2,'Second','original second');
        "#,
    )
    .unwrap();
    conn
}

fn key() -> ChapterIdentity {
    ChapterIdentity {
        account: 1,
        project: 1,
        source: 1,
        chapter: 1,
    }
}

#[test]
fn web_save_is_scoped_escaped_and_not_quality_accepted() {
    let mut conn = fixture();
    let source = prepare_source(&conn, Path::new("fixture"), key()).unwrap();
    let item = web_item(&source, "Gemini", "Текст <script> & продолжение").unwrap();
    commit_web_in(&mut conn, &source, &item).unwrap();
    let row = chapter_view::translation_row(&conn, 1, 1, 1, 1).unwrap();
    assert_eq!(row["translated_text"], "Текст <script> & продолжение");
    assert_eq!(
        row["translated_html"],
        "<p>Текст &lt;script&gt; &amp; продолжение</p>"
    );
    assert_eq!(row["translation_status"], "translated");
    assert_eq!(row["translation_quality_status"], "");
    assert_eq!(row["translation_revision_id"], 0);
    assert_eq!(row["translation_source_hash"], source.source_hash());
    assert_eq!(row["source_text"], "original");
    assert!(commit_web_in(&mut conn, &source, &item).is_err());
    let other = chapter_view::translation_row(&conn, 1, 1, 1, 2).unwrap();
    assert_eq!(other["translated_text"], "");
    let wrong = ChapterIdentity {
        account: 2,
        ..key()
    };
    assert!(prepare_source(&conn, Path::new("fixture"), wrong).is_err());
}

#[test]
fn web_save_refuses_stale_manual_published_or_active_targets() {
    for sql in [
        "UPDATE source_chapters SET source_text='changed' WHERE id=1",
        "UPDATE source_chapters SET translation_edited_at='now' WHERE id=1",
        "UPDATE source_chapters SET publish_status='published' WHERE id=1",
        "UPDATE source_chapters SET translation_status='translating' WHERE id=1",
    ] {
        let mut conn = fixture();
        let source = prepare_source(&conn, Path::new("fixture"), key()).unwrap();
        let item = web_item(&source, "Gemini", "translation").unwrap();
        conn.execute_batch(sql).unwrap();
        assert!(commit_web_in(&mut conn, &source, &item).is_err(), "{sql}");
        let row = chapter_view::translation_row(&conn, 1, 1, 1, 1).unwrap();
        assert_eq!(row["translated_text"], "");
    }
    let conn = fixture();
    let source = prepare_source(&conn, Path::new("fixture"), key()).unwrap();
    assert!(web_item(&source, "Gemini", "  ").is_err());
}

#[test]
fn active_target_is_refused_before_any_provider_submission() {
    let conn = fixture();
    conn.execute_batch(
        "UPDATE source_chapters SET translation_status='translating' WHERE id=1",
    )
    .unwrap();
    assert!(prepare_source(&conn, Path::new("fixture"), key()).is_err());
    let other = ChapterIdentity {
        chapter: 2,
        ..key()
    };
    assert!(prepare_source(&conn, Path::new("fixture"), other).is_ok());
}
