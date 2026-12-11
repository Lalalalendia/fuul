use super::model::Inventory;
use serde_json::json;

#[test]
fn coverage_blocks_active_wrong_creator_and_unverified_parts() {
    let mut book = Inventory::default();
    book.ready.extend(1..=10);
    for (index, status, method, url) in [
        (
            1,
            "published",
            "manual",
            "https://boosty.to/owner/posts/abcdef1234",
        ),
        (2, "uploading", "", ""),
        (
            3,
            "published",
            "browser",
            "https://boosty.to/other/posts/abcdef1234",
        ),
        (4, "ready", "", ""),
    ] {
        book.local(
            &json!({"chapter_index":index,"status":status,"confirmation_method":method,
            "remote_url":url,"creator_slug":"owner"}),
        )
        .unwrap();
    }
    book.external(&json!({"first_chapter_index":5,"last_chapter_index":6,
        "confirmation_status":"linked","publication_state":"published",
        "creator_slug":"other","remote_url":"https://boosty.to/other/posts/abcdef5555"}))
        .unwrap();
    book.external(&json!({"first_chapter_index":7,"last_chapter_index":7,
        "confirmation_status":"confirmed","publication_state":"scheduled",
        "creator_slug":"owner","remote_url":"https://boosty.to/owner/posts/abcdef6666"}))
        .unwrap();
    let detail = book.detail(1);
    assert_eq!(detail["published"], json!([1]));
    assert_eq!(detail["scheduled"], json!([7]));
    assert_eq!(detail["queued"], json!([4]));
    assert_eq!(detail["needs_review"], json!([2, 3, 5, 6]));
    assert_eq!(detail["not_planned"], json!([8, 9, 10]));
}

#[test]
fn corrupt_external_interval_cannot_exhaust_memory() {
    let mut book = Inventory::default();
    assert!(book
        .external(&json!({"first_chapter_index":1,"last_chapter_index":i64::MAX}))
        .is_err());
    assert!(book
        .external(&json!({"first_chapter_index":0,"last_chapter_index":1}))
        .is_err());
}
