use super::SortSpec;
use crate::desktop::ProjectView;
use chrono::NaiveDate;
use serde_json::{json, Value};

fn today() -> NaiveDate {
    NaiveDate::from_ymd_opt(2031, 1, 1).unwrap()
}

fn rows() -> Vec<Value> {
    vec![
        json!({"id":1,"account_id":1,"rulate_book_id":400,"title_ru":"Straße","lifecycle_status":"active","source_chapter_count":10,"translated_chapter_count":4,"rulate_chapter_count":5,"rulate_bookmark_count":0,"cover_url":"cover","source_domain_display":"Z","delayed_chapter_count":1,"delayed_until":"2031-01-03"}),
        json!({"id":2,"account_id":1,"rulate_book_id":300,"title_ru":"STRASSE","lifecycle_status":"active","source_chapter_count":20,"translated_chapter_count":10,"rulate_chapter_count":0,"rulate_bookmark_count":null,"source_domain_display":"a"}),
        json!({"id":3,"account_id":1,"rulate_book_id":200,"title_ru":"Ёж","lifecycle_status":"archive","source_chapter_count":8,"translated_chapter_count":4,"rulate_chapter_count":2,"rulate_bookmark_count":9}),
        json!({"id":4,"account_id":1,"rulate_book_id":100,"title_ru":"Пин","lifecycle_status":"completed","is_pinned":1}),
        json!({"id":5,"account_id":1,"rulate_book_id":500,"title_ru":"Перевод","lifecycle_status":"active","stage":"translator","status":"translation_running"}),
    ]
}

fn ids(rows: &[Value]) -> Vec<i64> {
    rows.iter().map(|r| r["id"].as_i64().unwrap()).collect()
}

#[test]
fn all_ten_columns_and_clear_sort_keep_original_groups_and_numeric_keys() {
    let expected = [
        [4, 5, 1, 2, 3],
        [4, 5, 1, 2, 3],
        [4, 5, 2, 3, 1],
        [4, 5, 2, 3, 1],
        [4, 5, 3, 2, 1],
        [4, 5, 3, 2, 1],
        [4, 5, 1, 3, 2],
        [4, 5, 2, 3, 1],
        [4, 5, 2, 3, 1],
        [4, 5, 2, 1, 3],
    ];
    for (column, order) in expected.into_iter().enumerate() {
        let mut data = rows();
        SortSpec::new(column as i32, false, today())
            .unwrap()
            .apply(&mut data);
        assert_eq!(ids(&data), order, "ascending {column}");
        SortSpec::new(column as i32, true, today())
            .unwrap()
            .apply(&mut data);
        assert_eq!(&ids(&data)[..2], &[4, 5], "descending {column}");
    }
    let mut data = rows();
    SortSpec::new(-1, false, today()).unwrap().apply(&mut data);
    assert_eq!(ids(&data), [4, 5, 2, 1, 3]);
}

#[test]
fn selection_is_identity_based_across_sort_and_account_reload() {
    let mut view = ProjectView::default();
    view.switch(Some(1));
    view.install(1, rows()).unwrap();
    view.select(&[1, 3]);
    view.set_sort(3, false, today()).unwrap();
    assert_eq!(view.selected_ids(), [1, 3]);
    assert_eq!(
        view.rows().map(super::id).collect::<Vec<_>>(),
        [4, 5, 2, 3, 1]
    );
    view.switch(Some(2));
    view.switch(Some(1));
    view.install(1, rows()).unwrap();
    assert_eq!(view.selected_ids(), [1, 3]);
    assert_eq!(
        view.rows().map(super::id).collect::<Vec<_>>(),
        [4, 5, 2, 3, 1]
    );
    view.select(&[]);
    view.set_sort(9, true, today()).unwrap();
    assert!(view.selected_ids().is_empty());
    assert!(view.set_sort(10, true, today()).is_err());
}
