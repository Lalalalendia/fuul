use super::{decode_response, documents, validate_response};
use serde_json::json;

#[test]
fn damaged_middle_entry_does_not_hide_later_complete_chapter() {
    let chapters = vec![
        ("a.xhtml".to_owned(), "<p>林月</p>".to_owned()),
        ("b.xhtml".to_owned(), "<p>甲</p>".to_owned()),
        ("c.xhtml".to_owned(), "<p>乙</p>".to_owned()),
    ];
    let docs = documents(&chapters, &json!({})).unwrap();
    let raw = r#"{"c0":{"summary":"first"},"c1":{"summary":INVALID},"c2":{"summary":"third"}}"#;
    let (payload, partial) = decode_response(raw, false, false).unwrap();
    assert!(partial);
    let (rows, missing) = validate_response(&payload, &docs).unwrap();
    assert_eq!(rows.len(), 2);
    assert_eq!(rows[1]["chapter_path"], "c.xhtml");
    assert_eq!(missing, vec!["c1"]);
    assert!(decode_response(raw, true, true).is_err());
}

#[test]
fn no_positional_mapping_and_no_invented_semantic_keys() {
    let docs = documents(
        &[("a.xhtml".into(), "<p>林月 北冥宗</p>".into())],
        &json!({}),
    )
    .unwrap();
    let payload = json!([{"summary":"no identity"}]);
    assert_eq!(validate_response(&payload, &docs).unwrap().1, vec!["c0"]);
    let payload = json!({"data":[{"chapter_path":"a.xhtml","context":{"summary":"scene"},
        "semantic_terms":[{"source":"林月","suggested_ru":"Линь Юэ","aliases":["北冥宗","伪"]},
            {"source":"伪","suggested_ru":"Ложный"},{"source":"北冥宗","suggested_ru":"北冥宗"}]}]});
    let (rows, missing) = validate_response(&payload, &docs).unwrap();
    assert!(missing.is_empty());
    assert_eq!(rows[0]["semantic_terms"].as_array().unwrap().len(), 1);
    assert_eq!(rows[0]["semantic_terms"][0]["aliases"], json!(["北冥宗"]));
}
