use super::{Queue, Requeue};
use serde_json::json;
use std::{
    collections::HashSet,
    fs,
    sync::{
        atomic::{AtomicU64, Ordering},
        Arc,
    },
    thread,
    time::{SystemTime, UNIX_EPOCH},
};

static NEXT: AtomicU64 = AtomicU64::new(0);
const SIG: &str = "0123456789abcdef0123456789abcdef";

#[test]
fn priority_history_and_stale_owner() {
    let queue = Queue::new().unwrap();
    let payload = json!(["epub", "book", "one"]);
    assert!(queue.add("a", &payload, 0, 0.0).unwrap());
    assert!(queue.add("b", &payload, 1, 1.0).unwrap());
    assert!(queue.set_cost("b", 7).unwrap());
    let first = queue.claim("old").unwrap().unwrap();
    assert_eq!(first.task_id, "b");
    assert_eq!(first.request_cost, 7);
    assert_eq!(queue.rescue("old", 100.0).unwrap(), (1, 0));
    let rescued = queue.claim("new").unwrap().unwrap();
    assert_eq!(rescued.task_id, "b");
    assert!(!queue.complete("b", "old", Some(("bad", "gemini"))).unwrap());
    let replacement = json!(["epub","book","one",{"recovery_checkpoint":{"mode":"coverage_v2"}}]);
    assert!(queue
        .requeue(
            "b",
            "new",
            Requeue::Retry,
            Some(&replacement),
            Some("VALIDATION"),
            101.0
        )
        .unwrap());
    assert_eq!(queue.history("b").unwrap()["total_count"], 1);
    let next = queue.claim("new").unwrap().unwrap();
    assert_eq!(next.payload, replacement);
    assert!(queue
        .complete("b", "new", Some(("good", "gemini")))
        .unwrap());
    assert!(!queue.add("b", &payload, 0, 3.0).unwrap());
    assert_eq!(queue.claim("new").unwrap().unwrap().task_id, "a");
}

#[test]
fn concurrent_claims_are_unique() {
    let queue = Arc::new(Queue::new().unwrap());
    for i in 0..64 {
        queue
            .add(&i.to_string(), &json!(["epub", "book", i]), 0, f64::from(i))
            .unwrap();
    }
    let workers: Vec<_> = (0..8)
        .map(|worker| {
            let queue = Arc::clone(&queue);
            thread::spawn(move || {
                let mut ids = Vec::new();
                while let Some(task) = queue.claim(&worker.to_string()).unwrap() {
                    ids.push(task.task_id);
                }
                ids
            })
        })
        .collect();
    let all: Vec<_> = workers
        .into_iter()
        .flat_map(|w| w.join().unwrap())
        .collect();
    assert_eq!(all.len(), 64);
    assert_eq!(all.into_iter().collect::<HashSet<_>>().len(), 64);
}

#[test]
fn snapshot_rescues_only_active_and_rejects_other_book() {
    let dir = std::env::temp_dir().join(format!(
        "fuul-queue-{}-{}-{}",
        std::process::id(),
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos(),
        NEXT.fetch_add(1, Ordering::Relaxed)
    ));
    fs::create_dir(&dir).unwrap();
    let path = dir.join("queue.sqlite3");
    let queue = Queue::new().unwrap();
    for i in 0..3 {
        queue
            .add(&i.to_string(), &json!(["epub", "book", i]), 0, f64::from(i))
            .unwrap();
    }
    queue.claim("old").unwrap().unwrap();
    queue
        .complete("0", "old", Some(("saved", "gemini")))
        .unwrap();
    queue.claim("old").unwrap().unwrap();
    queue.save_snapshot(&path, "book.epub", SIG).unwrap();
    // Also cover replacing a previously published snapshot on Windows.
    queue.save_snapshot(&path, "book.epub", SIG).unwrap();
    assert!(Queue::restore_snapshot(&path, "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", 100.0).is_err());
    let recovered = Queue::restore_snapshot(&path, SIG, 100.0).unwrap();
    let next = recovered.claim("new").unwrap().unwrap();
    assert_eq!(next.task_id, "1");
    assert!(!recovered.complete("1", "old", None).unwrap());
    assert_eq!(recovered.claim("new").unwrap().unwrap().task_id, "2");
    assert!(recovered.claim("new").unwrap().is_none());
    fs::remove_dir_all(&dir).unwrap();
}
