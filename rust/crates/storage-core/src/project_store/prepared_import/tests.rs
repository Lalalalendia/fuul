use super::digest;
use crate::project_store::ProjectStore;
use rusqlite::{params, Connection};
use serde_json::{json, Value};

fn fixture() -> ProjectStore {
    let conn = Connection::open_in_memory().unwrap();
    conn.execute_batch(r#"
        CREATE TABLE project_sources(id INTEGER PRIMARY KEY,domain TEXT,external_book_id TEXT,toc_count INTEGER,updated_at TEXT DEFAULT '');
        CREATE TABLE source_chapters(project_source_id INTEGER,chapter_index INTEGER,chapter_title TEXT,
          chapter_url TEXT DEFAULT '',source_text TEXT DEFAULT '',text_len INTEGER DEFAULT 0,parse_status TEXT DEFAULT 'toc',parse_error TEXT DEFAULT '',
          translated_text TEXT DEFAULT '',translated_html TEXT DEFAULT '',translated_text_len INTEGER DEFAULT 0,translation_status TEXT DEFAULT '',
          translation_error TEXT DEFAULT '',translation_source_hash TEXT DEFAULT '',translation_qc_json TEXT DEFAULT '{}',
          translation_quality_status TEXT DEFAULT '',translation_quality_json TEXT DEFAULT '{}',translation_revision_id INTEGER DEFAULT 0,
          translated_at TEXT DEFAULT '',translation_edited_at TEXT DEFAULT '',publish_status TEXT DEFAULT '',publish_error TEXT DEFAULT '',
          updated_at TEXT DEFAULT '',UNIQUE(project_source_id,chapter_index));
        INSERT INTO project_sources VALUES(1,'file','prepared-translations-project-1',0,''),(2,'example.test','book',400,'');
        INSERT INTO source_chapters(project_source_id,chapter_index,chapter_title,chapter_url,source_text,text_len)
          VALUES(2,301,'原文标题','https://example.test/301','原文',2);
    "#).unwrap();
    ProjectStore { conn }
}

fn item(index: i64, text: &str) -> Value {
    json!({"chapter_index":index,"chapter_title":format!("Глава {index}"),
        "translated_text":text,"translated_html":format!("<p>{text}</p>")})
}

fn old(store: &ProjectStore, source: i64, index: i64) -> Value {
    store.get_chapter(source, index).unwrap()
}

#[test]
fn import_is_atomic_and_uses_actual_count_for_file_source() {
    let mut store = fixture();
    let report = store
        .import_prepared_chapter_translations(1, &[item(301, "Первый"), item(350, "林月 🐼")])
        .unwrap();
    assert_eq!(report["created_source_rows"], 2);
    assert_eq!(report["chapter_indexes"], json!([301, 350]));
    assert_eq!(old(&store, 1, 350)["translation_status"], "edited");
    assert_eq!(old(&store, 1, 350)["translated_text_len"], 4);
    assert_eq!(old(&store, 1, 350)["source_text"], "");
    assert_eq!(
        store
            .conn
            .query_row(
                "SELECT toc_count FROM project_sources WHERE id=1",
                [],
                |r| r.get::<_, i64>(0)
            )
            .unwrap(),
        2
    );
    assert!(store
        .import_prepared_chapter_translations(1, &[item(351, "a"), item(351, "b")])
        .is_err());
    assert!(store
        .import_prepared_chapter_translations(1, &[item(351, "a"), item(352, " ")])
        .is_err());
    assert!(old(&store, 1, 351).is_null());
}

#[test]
fn existing_source_metadata_and_reviewed_replacement_are_preserved() {
    let mut store = fixture();
    let first = item(301, "old");
    store
        .import_prepared_chapter_translations(2, &[first.clone()])
        .unwrap();
    let row = old(&store, 2, 301);
    assert_eq!(row["chapter_title"], "原文标题");
    assert_eq!(row["chapter_url"], "https://example.test/301");
    assert_eq!(row["source_text"], "原文");
    assert_eq!(
        store
            .import_prepared_chapter_translations(2, &[first])
            .unwrap()["unchanged"],
        1
    );
    let mut next = item(301, "new");
    assert_eq!(
        store
            .import_prepared_chapter_translations(2, &[next.clone()])
            .unwrap()["skipped_conflicts"],
        1
    );
    next["on_conflict"] = json!("replace");
    next["expected_translation_hash"] = json!("stale");
    assert!(store
        .import_prepared_chapter_translations(2, &[item(302, "uncommitted"), next.clone()])
        .is_err());
    assert!(old(&store, 2, 302).is_null());
    next["expected_translation_hash"] = json!(digest("old"));
    assert_eq!(
        store
            .import_prepared_chapter_translations(2, &[next])
            .unwrap()["imported"],
        1
    );
    assert_eq!(old(&store, 2, 301)["translated_text"], "new");
}

#[test]
fn published_and_publishing_are_never_overwritten() {
    let mut store = fixture();
    store
        .import_prepared_chapter_translations(1, &[item(1, "old"), item(2, "old")])
        .unwrap();
    for (index, status) in [(1, "published"), (2, "publishing")] {
        store
            .conn
            .execute(
                "UPDATE source_chapters SET publish_status=? WHERE chapter_index=?",
                params![status, index],
            )
            .unwrap();
        let mut next = item(index, "replacement");
        next["on_conflict"] = json!("replace");
        next["expected_translation_hash"] = json!(digest("old"));
        assert_eq!(
            store
                .import_prepared_chapter_translations(1, &[next])
                .unwrap()["skipped_published"],
            1
        );
        assert_eq!(old(&store, 1, index)["translated_text"], "old");
    }
}
