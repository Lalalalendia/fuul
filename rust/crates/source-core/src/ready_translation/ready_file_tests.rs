use super::{load_ready_files, reviewed_book_candidates};
use crate::txt_structure::scan;
use std::{
    fs,
    path::PathBuf,
    time::{SystemTime, UNIX_EPOCH},
};

struct Fixture(PathBuf);
impl Fixture {
    fn new() -> Self {
        let path = std::env::temp_dir().join(format!(
            "fuul-ready-files-{}-{}",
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

#[test]
fn explicit_chapter_numbers_outrank_file_order() {
    let f = Fixture::new();
    let a = f.0.join("Глава 350.txt");
    let b = f.0.join("Глава 301.txt");
    fs::write(&a, "Глава 350\n\nТекст 350 🐼").unwrap();
    fs::write(&b, "Глава 301\n\nТекст 301").unwrap();
    let rows = load_ready_files(&[a, b]).unwrap();
    assert_eq!(rows[0]["chapter_index"], 301);
    assert_eq!(rows[0]["translated_text"], "Текст 301");
    assert_eq!(rows[1]["chapter_index"], 350);
    assert!(load_ready_files(&[]).is_err());
}

#[test]
fn reviewed_boundaries_preserve_partial_book_numbers_and_reject_hidden_preamble() {
    let text = "Вступление\n\nГлава 301\nПервый.\n\nВторой.\nГлава 302\nДальше.";
    let boundaries = scan(text, Some(r"^Глава\s+\d+")).unwrap();
    assert!(reviewed_book_candidates(text, boundaries.clone(), "book.txt", false).is_err());
    let rows = reviewed_book_candidates(text, boundaries, "book.txt", true).unwrap();
    assert_eq!(rows[0]["chapter_index"], 301);
    assert_eq!(rows[0]["translated_text"], "Первый.\n\nВторой.");
    assert_eq!(rows[1]["chapter_index"], 302);
    assert!(reviewed_book_candidates(text, Vec::new(), "book.txt", true).is_err());
}
