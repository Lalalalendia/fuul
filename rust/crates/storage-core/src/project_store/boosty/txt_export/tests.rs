use super::{export_boosty_parts_txt, part::safe_filename, TxtExportOptions};
use crate::project_store::ProjectStore;
use rusqlite::Connection;
use serde_json::{json, Value};
use std::{
    collections::BTreeMap,
    fs,
    path::{Path, PathBuf},
    time::{SystemTime, UNIX_EPOCH},
};

struct Fixture(PathBuf);

impl Fixture {
    fn new() -> Self {
        let path = std::env::temp_dir().join(format!(
            "fuul-txt-test-{}-{}",
            std::process::id(),
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap()
                .as_nanos()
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

fn options(levels: &BTreeMap<i64, String>) -> TxtExportOptions<'_> {
    TxtExportOptions {
        book_title: "Моя книга: начало / продолжение",
        rulate_book_id: 123,
        creator_slug: "owner",
        project_id: 6,
        account_id: 2,
        timestamp: "20300101_120000",
        level_names: levels,
    }
}

fn post(n: i64, body: &str) -> Value {
    json!({
        "id":n,"part_number":n,"project_id":6,"account_id":2,
        "first_chapter_index":n*10-9,"last_chapter_index":n*10,
        "title":format!("Книга, часть {n}"),"body_text":body,
        "status":"ready","scheduled_at":"2030-01-01T12:00",
        "access_mode":"subscribers","subscription_level_id":7
    })
}

fn literal(path: &Path) -> String {
    let bytes = fs::read(path).unwrap();
    assert!(bytes.starts_with(b"\xef\xbb\xbf"));
    String::from_utf8(bytes[3..].to_vec()).unwrap()
}

#[test]
fn exact_body_bom_and_metadata_separated() {
    let f = Fixture::new();
    let levels = BTreeMap::from([(7, "VIP 200 руб.".into())]);
    let opt = options(&levels);
    let original = "Глава 1\n\nПервый абзац.\r\n— Диалог.\r\n\r\n林月 🐼";
    let rows = [post(1, original)];
    let result = export_boosty_parts_txt(&rows, &f.0, &opt, |_, _| Ok(())).unwrap();
    assert_eq!(result.part_count, 1);
    assert_eq!(result.char_count, original.chars().count());
    assert_eq!(
        literal(&result.directory.join("Часть_0001_Главы_00001-00010.txt")),
        original
    );
    let index = literal(&result.directory.join("00_ЗАГОЛОВКИ_И_ДАТЫ.txt"));
    assert!(index.contains("VIP 200 руб."));
    assert!(index.contains("2030-01-01 12:00"));
    assert!(!index.contains(original));
    assert!(result
        .directory
        .file_name()
        .unwrap()
        .to_string_lossy()
        .contains("Моя книга_ начало _ продолжение"));
    let csv = literal(&result.directory.join("00_ПЛАН_ЧАСТЕЙ.csv"));
    assert!(csv.contains("Книга, часть 1"));
    assert!(csv.contains("\r\n"));
}

#[test]
fn repeat_never_overwrites_and_abort_leaves_no_partial_directory() {
    let f = Fixture::new();
    let levels = BTreeMap::new();
    let opt = options(&levels);
    let a = export_boosty_parts_txt(&[post(1, "старый")], &f.0, &opt, |_, _| Ok(())).unwrap();
    let b = export_boosty_parts_txt(&[post(1, "новый")], &f.0, &opt, |_, _| Ok(())).unwrap();
    assert_ne!(a.directory, b.directory);
    assert_eq!(
        literal(&a.directory.join("Часть_0001_Главы_00001-00010.txt")),
        "старый"
    );
    let rows = [post(1, "a"), post(2, "b")];
    assert!(export_boosty_parts_txt(&rows, &f.0, &opt, |_, _| Err("stop fixture".into())).is_err());
    assert_eq!(fs::read_dir(&f.0).unwrap().count(), 2);
}

#[test]
fn rejects_empty_duplicate_cross_scope_and_unsafe_filename() {
    let f = Fixture::new();
    let levels = BTreeMap::new();
    let opt = options(&levels);
    let mut foreign = post(2, "body");
    foreign["account_id"] = json!(99);
    for rows in [
        vec![],
        vec![post(1, "a"), post(1, "b")],
        vec![post(1, " ")],
        vec![foreign],
    ] {
        assert!(export_boosty_parts_txt(&rows, &f.0, &opt, |_, _| Ok(())).is_err());
    }
    assert_eq!(fs::read_dir(&f.0).unwrap().count(), 0);
    assert_eq!(safe_filename("CON", 40), "_CON");
    assert_eq!(safe_filename("LPT2.txt", 40), "_LPT2.txt");
    assert_eq!(safe_filename("..", 40), "Книга");
    assert_eq!(safe_filename("x/y:z", 40), "x_y_z");
}

#[test]
fn bulk_422_parts_are_exact_and_progress_is_ordered() {
    let f = Fixture::new();
    let levels = BTreeMap::new();
    let opt = options(&levels);
    let rows: Vec<_> = (1..=422)
        .rev()
        .map(|n| post(n, &format!("Глава {n}\n\n{}", "Текст. 🐼\n\n".repeat(20))))
        .collect();
    let mut progress = Vec::new();
    let result = export_boosty_parts_txt(&rows, &f.0, &opt, |done, total| {
        progress.push((done, total));
        Ok(())
    })
    .unwrap();
    assert_eq!(result.part_count, 422);
    assert_eq!(fs::read_dir(&result.directory).unwrap().count(), 424);
    assert_eq!(progress.first(), Some(&(1, 422)));
    assert_eq!(progress.last(), Some(&(422, 422)));
    for row in &rows {
        let n = row["part_number"].as_i64().unwrap();
        assert_eq!(
            literal(&result.directory.join(format!(
                "Часть_{n:04}_Главы_{:05}-{:05}.txt",
                n * 10 - 9,
                n * 10
            ))),
            row["body_text"].as_str().unwrap()
        );
    }
}

#[test]
fn saved_selection_is_read_only_and_uncertain_requires_inspection() {
    let f = Fixture::new();
    let levels = BTreeMap::new();
    let opt = options(&levels);
    let conn = Connection::open_in_memory().unwrap();
    conn.execute_batch(r#"
        CREATE TABLE boosty_subscription_levels(id INTEGER PRIMARY KEY,name TEXT);
        CREATE TABLE boosty_posts(id INTEGER PRIMARY KEY,project_id INTEGER,account_id INTEGER,part_number INTEGER,
          first_chapter_index INTEGER,last_chapter_index INTEGER,title TEXT,body_text TEXT,status TEXT,
          remote_url TEXT,subscription_level_id INTEGER,scheduled_at TEXT,access_mode TEXT);
        INSERT INTO boosty_posts VALUES(1,6,2,1,1,10,'Книга(1)','original','ready','',NULL,'2030-01-01T12:00','public'),
          (2,6,2,2,11,20,'Книга(2)','uncertain body','uncertain','',NULL,'2030-01-02T12:00','public'),
          (3,6,3,3,21,30,'Книга(3)','other owner','ready','',NULL,'2030-01-03T12:00','public');
    "#).unwrap();
    let store = ProjectStore { conn };
    let before = store.boosty_posts(6).unwrap();
    assert!(store
        .export_saved_boosty_parts_txt(&[1, 2], &f.0, &opt, false, |_, _| Ok(()))
        .is_err());
    assert!(store
        .export_saved_boosty_parts_txt(&[3], &f.0, &opt, true, |_, _| Ok(()))
        .is_err());
    assert!(store
        .export_saved_boosty_parts_txt(&[1, 1], &f.0, &opt, true, |_, _| Ok(()))
        .is_err());
    assert_eq!(fs::read_dir(&f.0).unwrap().count(), 0);
    let saved = store
        .export_saved_boosty_parts_txt(&[1], &f.0, &opt, false, |_, _| Ok(()))
        .unwrap();
    assert_eq!(
        literal(&saved.directory.join("Часть_0001_Главы_00001-00010.txt")),
        "original"
    );
    let review = store
        .export_saved_boosty_parts_txt(&[2], &f.0, &opt, true, |_, _| Ok(()))
        .unwrap();
    assert!(literal(&review.directory.join("00_ЗАГОЛОВКИ_И_ДАТЫ.txt")).contains("uncertain"));
    assert_eq!(store.boosty_posts(6).unwrap(), before);
}
