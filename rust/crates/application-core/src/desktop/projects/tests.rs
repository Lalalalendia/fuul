use super::{id, LifecycleFilters, ProjectView};
use serde_json::{json, Value};

fn row(id: i64, account: i64, book: i64, state: &str, pinned: bool, running: bool) -> Value {
    json!({"id":id,"account_id":account,"rulate_book_id":book,"lifecycle_status":state,
        "is_pinned":i64::from(pinned),"stage":if running{"translator"}else{""},
        "status":if running{"translation_running"}else{""}})
}

#[test]
fn pinned_then_translating_then_descending_rulate_id_and_view_only_filters() {
    let mut view = ProjectView::default();
    view.switch(Some(1));
    view.install(
        1,
        vec![
            row(1, 1, 400, "active", false, false),
            row(2, 1, 100, "archive", true, false),
            row(3, 1, 200, "completed", false, true),
            row(4, 1, 300, "active", false, false),
            row(5, 1, 999, "unknown", false, false),
        ],
    )
    .unwrap();
    assert_eq!(view.rows().map(id).collect::<Vec<_>>(), [2, 3, 1, 4]);
    view.select(&[2, 3, 999]);
    assert_eq!(view.selected_ids(), [2, 3]);
    view.set_filters(LifecycleFilters {
        active: true,
        completed: false,
        archive: false,
    });
    assert_eq!(view.rows().map(id).collect::<Vec<_>>(), [1, 4]);
    assert_eq!(view.selected_ids(), [1]);
    view.set_filters(LifecycleFilters {
        active: false,
        completed: false,
        archive: false,
    });
    assert_eq!(view.rows().count(), 0);
    assert!(view.selected_ids().is_empty());
    view.set_filters(LifecycleFilters::default());
    assert_eq!(view.rows().count(), 4);
}

#[test]
fn selection_is_restored_by_id_and_foreign_or_duplicate_batches_fail_closed() {
    let mut view = ProjectView::default();
    let rows = vec![
        row(1, 1, 100, "active", false, false),
        row(2, 1, 200, "active", false, false),
    ];
    view.switch(Some(1));
    view.install(1, rows.clone()).unwrap();
    view.select(&[1]);
    view.switch(Some(2));
    assert!(view.selected_ids().is_empty());
    assert!(view.install(1, rows.clone()).is_err());
    assert!(view.install(2, rows.clone()).is_err());
    view.install(2, vec![row(3, 2, 300, "active", false, false)])
        .unwrap();
    view.switch(Some(1));
    view.install(1, rows).unwrap();
    assert_eq!(view.selected_ids(), [1]);
    assert!(view
        .install(
            1,
            vec![
                row(1, 1, 100, "active", false, false),
                row(1, 1, 101, "active", false, false)
            ]
        )
        .is_err());
    assert_eq!(view.selected_ids(), [1]);
}
