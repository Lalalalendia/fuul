//! Scoped flag changes use the same WAL fixture as settlement tests.
use super::{
    monitor_flag::set_monitor_flag,
    tests::{Scratch, SCOPE, preserved},
};
use crate::project_store::{base::ProjectStore, workspace_exchange::Scope};

#[test]
fn monitor_flag_is_scoped_and_compare_and_swap() {
    let root = Scratch::new();
    let mut store = root.store();
    store
        .conn
        .execute(
            "UPDATE project_sources SET next_check_at='2026-08-25T00:00:00Z'",
            [],
        )
        .unwrap();
    let foreign = Scope {
        account: 99,
        ..SCOPE
    };
    assert!(set_monitor_flag(&mut store, &root.0, foreign, true, false).is_err());
    assert!(set_monitor_flag(&mut store, &root.0, SCOPE, false, true).is_err());
    set_monitor_flag(&mut store, &root.0, SCOPE, true, false).unwrap();
    let flags = |store: &ProjectStore| {
        store
            .conn
            .query_row(
                "SELECT auto_check,next_check_at FROM project_sources",
                [],
                |row| Ok((row.get::<_, i64>(0)?, row.get::<_, String>(1)?)),
            )
            .unwrap()
    };
    assert_eq!(flags(&store), (0, "2026-08-25T00:00:00Z".into()));
    assert!(set_monitor_flag(&mut store, &root.0, SCOPE, true, false).is_err());
    store
        .conn
        .execute("INSERT INTO project_source_catalog_links VALUES(2)", [])
        .unwrap();
    assert!(set_monitor_flag(&mut store, &root.0, SCOPE, false, true).is_err());
    store
        .conn
        .execute("DELETE FROM project_source_catalog_links", [])
        .unwrap();
    store
        .conn
        .execute("UPDATE project_sources SET toc_count=2", [])
        .unwrap();
    assert!(set_monitor_flag(&mut store, &root.0, SCOPE, false, true).is_err());
    assert_eq!(flags(&store), (0, "2026-08-25T00:00:00Z".into()));
    store
        .conn
        .execute("UPDATE project_sources SET toc_count=1", [])
        .unwrap();
    set_monitor_flag(&mut store, &root.0, SCOPE, false, true).unwrap();
    assert_eq!(flags(&store), (1, String::new()));
    preserved(&root, &store);
}
