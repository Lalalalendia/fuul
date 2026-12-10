use super::{shared_profile, Profile};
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
