use super::{initialize_new_profile, shared_profile, Profile};
use std::{
    fs,
    path::PathBuf,
    sync::atomic::{AtomicI64, Ordering},
};

static NEXT: AtomicI64 = AtomicI64::new(100_000);

struct Fixture(PathBuf, i64);
impl Fixture {
    fn new() -> Self {
        let id = NEXT.fetch_add(1, Ordering::Relaxed);
        let path = std::env::temp_dir().join(format!(
            "fuul-browser-{}-{}-{id}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        fs::create_dir(&path).unwrap();
        Self(path, id)
    }
}
impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

#[test]
fn legacy_profile_name_and_account_exclusivity() {
    let f = Fixture::new();
    let path = shared_profile(&f.0, f.1, "  测试 Alice / Bob  ").unwrap();
    assert_eq!(
        path.file_name().unwrap().to_str().unwrap(),
        format!("acc_{}__Alice_Bob", f.1)
    );
    let owned = Profile::acquire(&f.0, f.1, "  测试 Alice / Bob  ").unwrap();
    assert!(owned.path.join(".lock").is_file());
    assert!(owned.path.join(".my_project_profile.json").is_file());
    assert!(Profile::acquire(&f.0, f.1, "renamed").is_err());
    let data = owned.path.join("preserve.txt");
    fs::write(&data, b"existing browser data").unwrap();
    drop(owned);
    let reopened = Profile::acquire(&f.0, f.1, "  测试 Alice / Bob  ").unwrap();
    assert_eq!(fs::read(data).unwrap(), b"existing browser data");
    drop(reopened);
    assert!(!path.join(".lock").exists());
}

#[test]
fn uncertain_or_unmarked_profile_is_not_destroyed() {
    let f = Fixture::new();
    let path = shared_profile(&f.0, f.1, "owner").unwrap();
    fs::create_dir_all(&path).unwrap();
    fs::write(path.join("old.txt"), b"preserve").unwrap();
    assert!(Profile::acquire(&f.0, f.1, "owner").is_err());
    assert_eq!(fs::read(path.join("old.txt")).unwrap(), b"preserve");
    fs::remove_file(path.join("old.txt")).unwrap();
    let mut owned = Profile::acquire(&f.0, f.1, "owner").unwrap();
    owned.retain_lock();
    drop(owned);
    let lock = fs::read(path.join(".lock")).unwrap();
    assert!(Profile::acquire(&f.0, f.1, "owner").is_err());
    assert_eq!(fs::read(path.join(".lock")).unwrap(), lock);
}

#[test]
fn explicit_legacy_profile_preserves_marker_data_and_lock() {
    let f = Fixture::new();
    let path = f.0.join("boosty_creator");
    assert!(Profile::acquire_existing(&path, f.1).is_err());
    assert!(!path.exists());
    fs::create_dir(&path).unwrap();
    let marker = path.join(".my_project_profile.json");
    let payload = format!(
        r#"{{"schema":1,"account_id":{},"created_at":"legacy"}}"#,
        f.1
    );
    fs::write(&marker, &payload).unwrap();
    let data = path.join("existing-session");
    fs::write(&data, b"preserve").unwrap();
    let profile = Profile::acquire_existing(&path, f.1).unwrap();
    assert_eq!(profile.path, path.canonicalize().unwrap());
    assert!(Profile::acquire_existing(&path, f.1).is_err());
    assert!(Profile::acquire_existing(&path, f.1 + 1_000_000).is_err());
    drop(profile);
    assert!(Profile::acquire_existing(&path, f.1 + 1_000_000).is_err());
    assert_eq!(fs::read_to_string(marker).unwrap(), payload);
    assert_eq!(fs::read(data).unwrap(), b"preserve");
    assert!(!path.join(".lock").exists());
    assert!(Profile::acquire_existing(&path, f.1).is_ok());
}

#[test]
fn explicit_unmarked_nonempty_profile_is_never_reset() {
    let f = Fixture::new();
    let path = f.0.join("boosty_unmarked");
    fs::create_dir(&path).unwrap();
    let data = path.join("existing-session");
    fs::write(&data, b"preserve").unwrap();
    assert!(Profile::acquire_existing(&path, f.1).is_err());
    assert_eq!(fs::read(data).unwrap(), b"preserve");
    assert!(!path.join(".my_project_profile.json").exists());
    assert!(!path.join(".lock").exists());
}

#[test]
fn new_profile_has_legacy_marker_and_never_adopts_an_existing_directory() {
    let f = Fixture::new();
    let root = f.0.canonicalize().unwrap();
    let path = root.join("boosty_new");
    initialize_new_profile(&path, f.1).unwrap();
    let marker = path.join(".my_project_profile.json");
    let bytes = fs::read(&marker).unwrap();
    let payload: serde_json::Value = serde_json::from_slice(&bytes).unwrap();
    assert_eq!(payload["schema"], 1);
    assert_eq!(payload["account_id"], f.1);
    assert!(!path.join(".lock").exists());
    assert!(Profile::acquire_existing(&path, f.1).is_ok());
    fs::write(path.join("existing-session"), b"preserve").unwrap();
    assert!(initialize_new_profile(&path, f.1).is_err());
    assert_eq!(fs::read(&marker).unwrap(), bytes);
    assert_eq!(
        fs::read(path.join("existing-session")).unwrap(),
        b"preserve"
    );
    let empty = root.join("empty");
    fs::create_dir(&empty).unwrap();
    assert!(initialize_new_profile(&empty, f.1).is_err());
    assert_eq!(fs::read_dir(&empty).unwrap().count(), 0);
    let invalid = root.join("invalid");
    assert!(initialize_new_profile(&invalid, 0).is_err());
    assert!(!invalid.exists());
}
