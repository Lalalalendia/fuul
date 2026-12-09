use super::Checkpoint;
use crate::queue::Queue;
use serde_json::json;
use std::{
    fs,
    path::PathBuf,
    sync::{
        atomic::{AtomicU64, Ordering},
        Arc,
    },
    thread,
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};

static NEXT: AtomicU64 = AtomicU64::new(0);

struct Fixture(PathBuf);

impl Fixture {
    fn new() -> Self {
        let root = std::env::temp_dir().join(format!(
            "fuul-checkpoint-{}-{}-{}",
            std::process::id(),
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap()
                .as_nanos(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&root).unwrap();
        Self(root)
    }
}

impl Drop for Fixture {
    fn drop(&mut self) {
        if let Err(error) = fs::remove_dir_all(&self.0) {
            if !thread::panicking() {
                panic!("fixture cleanup: {error}");
            }
        }
    }
}

#[test]
fn periodic_checkpoint_and_explicit_final_barrier() {
    let fixture = Fixture::new();
    let epub = fixture.0.join("book.epub");
    fs::write(&epub, b"synthetic book").unwrap();
    let path = fixture.0.join("queue.sqlite3");
    let queue = Arc::new(Queue::new().unwrap());
    assert!(Checkpoint::start(queue.clone(), &epub, &epub).is_err());
    assert!(queue.save_for_epub(&epub, &epub).is_err());
    assert_eq!(fs::read(&epub).unwrap(), b"synthetic book");
    let owner = Checkpoint::start(queue.clone(), &path, &epub).unwrap();
    queue
        .add("first", &json!(["epub", "book", "one"]), 0, 0.0)
        .unwrap();
    let start = Instant::now();
    while !path.exists() && start.elapsed() < Duration::from_secs(8) {
        thread::sleep(Duration::from_millis(25));
    }
    assert!(path.exists());
    let old = Queue::restore_for_epub(&path, &epub, 100.0).unwrap();
    assert_eq!(old.claim("old").unwrap().unwrap().task_id, "first");
    queue
        .add("second", &json!(["epub", "book", "two"]), 0, 1.0)
        .unwrap();
    let first = queue.claim("worker").unwrap().unwrap();
    queue.complete(&first.task_id, "worker", None).unwrap();
    owner.finish().unwrap();
    let restored = Queue::restore_for_epub(&path, &epub, 101.0).unwrap();
    assert_eq!(restored.claim("new").unwrap().unwrap().task_id, "second");
    assert!(restored.claim("new").unwrap().is_none());
}

#[test]
fn failed_save_preserves_previous_snapshot_and_retries() {
    let fixture = Fixture::new();
    let epub = fixture.0.join("book.epub");
    fs::write(&epub, b"original").unwrap();
    let path = fixture.0.join("queue.sqlite3");
    let queue = Arc::new(Queue::new().unwrap());
    let owner = Checkpoint::start(queue.clone(), &path, &epub).unwrap();
    owner.flush().unwrap();
    let previous = fs::read(&path).unwrap();
    queue
        .add("new", &json!(["epub", "book", "one"]), 0, 0.0)
        .unwrap();
    fs::write(&epub, b"changed content").unwrap();
    assert!(owner.flush().is_err());
    assert_eq!(fs::read(&path).unwrap(), previous);
    fs::write(&epub, b"original").unwrap();
    owner.flush().unwrap();
    assert!(!owner.flush().unwrap());
    owner.finish().unwrap();
    let restored = Queue::restore_for_epub(&path, &epub, 100.0).unwrap();
    assert_eq!(restored.claim("worker").unwrap().unwrap().task_id, "new");
}
