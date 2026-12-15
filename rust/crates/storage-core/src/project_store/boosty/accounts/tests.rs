use crate::project_store::ProjectStore;
use rusqlite::Connection;
use std::cell::Cell;

fn fixture() -> ProjectStore {
    let conn = Connection::open_in_memory().unwrap();
    conn.execute_batch(
        r#"
        CREATE TABLE boosty_accounts(
            id INTEGER PRIMARY KEY AUTOINCREMENT,creator_slug TEXT NOT NULL UNIQUE,
            profile_dir TEXT NOT NULL DEFAULT '',auth_status TEXT NOT NULL DEFAULT 'new',
            last_level_sync_at TEXT DEFAULT '',created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
    "#,
    )
    .unwrap();
    ProjectStore { conn }
}

#[test]
fn new_account_initializes_once_and_existing_bindings_are_never_rewritten() {
    let mut store = fixture();
    let root = std::env::temp_dir();
    let first = root.join("boosty_new_owner");
    let other = root.join("boosty_other_owner");
    let initialized = Cell::new(0);
    let row = store
        .register_new_boosty_account("new_owner", first.to_str().unwrap(), |id| {
            initialized.set(id);
            Ok(())
        })
        .unwrap();
    assert_eq!(row["id"], initialized.get());
    assert_eq!(row["auth_status"], "new");
    assert_eq!(row["profile_dir"], first.to_str().unwrap());
    store
        .boosty_auth_status(initialized.get(), "authorized")
        .unwrap();
    let before = store.boosty_accounts().unwrap();
    for (slug, path) in [
        ("new_owner", other.as_path()),
        ("NEW_OWNER", other.as_path()),
        ("other_owner", first.as_path()),
    ] {
        assert!(store
            .register_new_boosty_account(slug, path.to_str().unwrap(), |_| {
                panic!("existing binding must never initialize")
            })
            .is_err());
    }
    assert_eq!(store.boosty_accounts().unwrap(), before);
}

#[test]
fn failed_initializer_rolls_back_without_creating_account() {
    let mut store = fixture();
    let path = std::env::temp_dir().join("boosty_failed_new");
    assert!(store
        .register_new_boosty_account("failed_new", path.to_str().unwrap(), |_| {
            Err("local marker failed".into())
        })
        .is_err());
    assert!(store.boosty_accounts().unwrap().is_empty());
    assert!(store
        .register_new_boosty_account("../bad", path.to_str().unwrap(), |_| unreachable!())
        .is_err());
    assert!(store
        .register_new_boosty_account("good", "relative", |_| unreachable!())
        .is_err());
    assert!(store.boosty_accounts().unwrap().is_empty());
}

#[test]
fn existing_workspace_profile_replacement_requires_exact_revision_and_preserves_identity() {
    let mut store = fixture();
    let root = std::env::temp_dir();
    let legacy = root.join("legacy_boosty_owner");
    let native = root.join("native_boosty_owner");
    let row = store
        .register_new_boosty_account("owner", legacy.to_str().unwrap(), |_| Ok(()))
        .unwrap();
    let id = row["id"].as_i64().unwrap();
    store.boosty_auth_status(id, "authorized").unwrap();
    let before = store.boosty_account(id).unwrap();
    let expected = super::revision(&before);
    assert!(store
        .rebind_boosty_profile(id, "owner", "stale", native.to_str().unwrap(), || panic!(
            "stale revision must not create profile"
        ))
        .is_err());
    assert!(store
        .rebind_boosty_profile(id, "owner", &expected, native.to_str().unwrap(), || Err(
            "profile unavailable".into()
        ))
        .is_err());
    assert_eq!(store.boosty_account(id).unwrap(), before);
    store
        .rebind_boosty_profile(id, "owner", &expected, native.to_str().unwrap(), || Ok(()))
        .unwrap();
    let after = store.boosty_account(id).unwrap();
    assert_eq!(after["id"], id);
    assert_eq!(after["creator_slug"], "owner");
    assert_eq!(after["profile_dir"], native.to_str().unwrap());
    assert_eq!(after["auth_status"], "new");
}
