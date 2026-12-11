use super::{approved_path, owner_id, BoostyProfile};
use serde_json::json;
use std::{
    fs,
    path::PathBuf,
    sync::atomic::{AtomicU64, Ordering},
    time::SystemTime,
};

static SERIAL: AtomicU64 = AtomicU64::new(0);

struct Fixture(PathBuf);

impl Fixture {
    fn new() -> Self {
        let path = std::env::temp_dir().join(format!(
            "fuul-boosty-profile-{}-{}-{}",
            std::process::id(),
            SERIAL.fetch_add(1, Ordering::Relaxed),
            SystemTime::now()
                .duration_since(SystemTime::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        fs::create_dir(&path).unwrap();
        Self(path.canonicalize().unwrap())
    }
}

impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

#[test]
fn legacy_owner_namespace_is_checked() {
    assert_eq!(owner_id(1).unwrap(), 20_000_001);
    assert_eq!(owner_id(12).unwrap(), 20_000_012);
    assert!(owner_id(0).is_err());
    assert!(owner_id(-1).is_err());
    assert!(owner_id(i64::MAX).is_err());
}

#[test]
fn existing_row_path_is_preserved_and_cached_auth_is_not_used() {
    let f = Fixture::new();
    let path = f.0.join("custom-legacy-directory");
    fs::create_dir(&path).unwrap();
    let row = json!({
        "id":12,"creator_slug":"some_creator","profile_dir":path,"auth_status":"authorized"
    });
    let profile = BoostyProfile::from_row(&row).unwrap();
    assert_eq!(profile.account(), 12);
    assert_eq!(profile.owner, 20_000_012);
    assert_eq!(profile.creator(), "some_creator");
    assert_eq!(profile.path, path);
    let mut invalid = row.clone();
    invalid["creator_slug"] = json!("other/new-post");
    assert!(BoostyProfile::from_row(&invalid).is_err());
    invalid = row;
    invalid["profile_dir"] = json!("relative");
    assert!(BoostyProfile::from_row(&invalid).is_err());
}

#[test]
fn approved_root_rejects_missing_parent_and_unrelated_paths() {
    let f = Fixture::new();
    let root = f.0.join("profiles");
    let path = root.join("boosty_creator");
    let outside = f.0.join("outside");
    fs::create_dir_all(&path).unwrap();
    fs::create_dir(&outside).unwrap();
    assert_eq!(approved_path(&path, &root).unwrap(), path);
    assert!(approved_path(&root, &root).is_err());
    assert!(approved_path(&outside, &root).is_err());
    assert!(approved_path(&root.join("missing"), &root).is_err());
}

#[cfg(unix)]
#[test]
fn profile_symlink_and_nested_escape_are_refused() {
    use std::os::unix::fs::symlink;
    let f = Fixture::new();
    let root = f.0.join("profiles");
    let outside = f.0.join("outside");
    fs::create_dir(&root).unwrap();
    fs::create_dir_all(outside.join("nested")).unwrap();
    let link = root.join("link");
    symlink(&outside, &link).unwrap();
    assert!(approved_path(&link, &root).is_err());
    assert!(approved_path(&link.join("nested"), &root).is_err());
}
