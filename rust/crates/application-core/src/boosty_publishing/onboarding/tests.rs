use super::new_path;
use std::{
    fs,
    path::Path,
    sync::atomic::{AtomicU64, Ordering},
    time::{SystemTime, UNIX_EPOCH},
};

#[test]
fn legacy_path_is_direct_child_and_invalid_creator_cannot_escape() {
    static SERIAL: AtomicU64 = AtomicU64::new(0);
    let root = std::env::temp_dir().join(format!(
        "fuul-boosty-onboard-{}-{}-{}",
        std::process::id(),
        SERIAL.fetch_add(1, Ordering::Relaxed),
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos()
    ));
    fs::create_dir(&root).unwrap();
    assert_eq!(
        new_path(&root, "My_creator-1").unwrap(),
        root.canonicalize().unwrap().join("boosty_My_creator-1")
    );
    for slug in [
        "",
        "../owner",
        "a/b",
        "a\\b",
        "owner?x",
        "owner:stream",
        "作者",
    ] {
        assert!(new_path(&root, slug).is_err());
    }
    assert!(new_path(Path::new("relative"), "owner").is_err());
    assert!(new_path(&root.join("missing"), "owner").is_err());
    assert_eq!(fs::read_dir(&root).unwrap().count(), 0);
    fs::remove_dir(&root).unwrap();
}
