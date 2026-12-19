use super::{fiction_catalog, fiction_chapter};
use serde_json::{json, Value};

fn catalog(n: usize) -> String {
    fn push(values: &mut Vec<Value>, value: Value) -> usize {
        values.push(value);
        values.len() - 1
    }
    let mut values = Vec::new();
    let mut refs = Vec::new();
    for i in 1..=n {
        let id = push(&mut values, json!((5266143 + i).to_string()));
        let title = push(&mut values, json!(format!("Chapter {i}: Fixture")));
        refs.push(push(&mut values, json!({"chapter_id":id,"title":title})));
    }
    let chapters = push(&mut values, json!(refs));
    let list = push(&mut values, json!({"chapters":chapters}));
    let wrapper = push(&mut values, json!({"list":list}));
    push(
        &mut values,
        json!({"api-session:0:novel-chapters-test-book":wrapper}),
    );
    serde_json::to_string(&values).unwrap()
}

#[test]
fn catalogue_resolves_239_rows_in_order_and_checks_visible_count() {
    let raw = catalog(239);
    let rows = fiction_catalog("test-book", "239 chapters available", &raw).unwrap();
    assert_eq!(rows.len(), 239);
    assert_eq!(rows[220].title, "Chapter 221: Fixture");
    assert!(rows[220].url.ends_with("/5266364"));
    assert!(fiction_catalog("test-book", "240 chapters available", &raw).is_err());
    assert!(fiction_catalog("test", "239 chapters available", &raw).is_err());
    assert!(fiction_catalog("test-book", "239 chapters available", "[]").is_err());
    assert!(fiction_catalog("test-book", "5001 chapters available", &raw).is_err());
}

#[test]
fn chapter_snapshots_reject_truncation_and_preserve_paragraphs() {
    let mut snapshot = json!({"blocked":false,"restricted":false,
        "title":"Chapter 221: Fixture","paragraphs":["First paragraph.","Second paragraph."]});
    let page = fiction_chapter(&snapshot, "Chapter 221: Fixture").unwrap();
    assert_eq!(page.text, "First paragraph.\n\nSecond paragraph.");
    assert!(fiction_chapter(&snapshot, "Chapter 222").is_err());
    snapshot["restricted"] = json!(true);
    assert!(fiction_chapter(&snapshot, "Chapter 221: Fixture").is_err());
    snapshot["restricted"] = json!(false);
    snapshot["blocked"] = json!(true);
    assert!(fiction_chapter(&snapshot, "Chapter 221: Fixture").is_err());
    snapshot["blocked"] = json!(false);
    snapshot["paragraphs"] = json!([]);
    assert!(fiction_chapter(&snapshot, "Chapter 221: Fixture").is_err());
}
