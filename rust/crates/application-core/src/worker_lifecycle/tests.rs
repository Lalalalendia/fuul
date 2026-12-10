use super::FailureSettings;
use crate::{worker_dispatch::strategy, Error, Session};
use fuul_provider_core::network::Config;
use fuul_storage_core::queue::Queue;
use serde_json::json;
use std::{
    fs,
    path::PathBuf,
    sync::atomic::{AtomicU64, Ordering},
};

static NEXT: AtomicU64 = AtomicU64::new(0);

struct Fixture {
    session: Option<Session>,
    root: PathBuf,
}

impl Fixture {
    fn new() -> Self {
        let root = std::env::temp_dir().join(format!(
            "fuul-worker-{}-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&root).unwrap();
        let session = Session::open(
            json!({"models":{"test":{"id":"m","rpd":4,"rpm":0,"max_output_tokens":8192}}}),
            &json!({}),
            vec!["synthetic-key".into()],
            &root.join("rpd.sqlite"),
            Config::new(2, 0.0),
        )
        .unwrap();
        Self {
            session: Some(session),
            root,
        }
    }
}
impl Drop for Fixture {
    fn drop(&mut self) {
        self.session.take();
        if let Err(error) = fs::remove_dir_all(&self.root) {
            if !std::thread::panicking() {
                panic!("fixture cleanup: {error}");
            }
        }
    }
}

fn options(now: f64) -> FailureSettings<'static> {
    FailureSettings {
        chunk_on_error: false,
        fresh_budget_ok: false,
        network_warnings: 0,
        emergency_ids: &[],
        now,
    }
}

#[test]
fn original_counted_and_noncounted_failures_drive_owned_queue_history() {
    let f = Fixture::new();
    let lease = f.session.as_ref().unwrap().lease_key().unwrap().unwrap();
    let queue = Queue::new().unwrap();
    queue
        .add("chapter", &json!(["epub", "book", "one.xhtml"]), 0, 0.0)
        .unwrap();
    queue.claim_worker_task("worker").unwrap().unwrap();
    assert!(queue.claim_worker_task("worker").is_err());
    let claim = queue
        .worker_failure_claim("chapter", "worker")
        .unwrap()
        .unwrap();
    let network = lease
        .commit_worker_failure(
            &queue,
            &claim,
            "m",
            &json!({"kind":"NETWORK"}),
            options(1.0),
        )
        .unwrap();
    assert_eq!(network["status"], "REQUEUED_NON_COUNTABLE");
    assert_eq!(queue.history("chapter").unwrap()["total_count"], 0);
    for failure in 1..=3 {
        queue.claim_worker_task("worker").unwrap().unwrap();
        let claim = queue
            .worker_failure_claim("chapter", "worker")
            .unwrap()
            .unwrap();
        let result = lease
            .commit_worker_failure(
                &queue,
                &claim,
                "m",
                &json!({"kind":"VALIDATION"}),
                options(f64::from(failure) + 1.0),
            )
            .unwrap();
        assert_eq!(
            result["status"],
            if failure == 3 {
                "PERMANENT_FAILURE"
            } else {
                "REQUEUED_COUNTABLE"
            }
        );
        assert_eq!(queue.history("chapter").unwrap()["total_count"], failure);
        assert_eq!(
            strategy("epub", failure as u64).unwrap()["stream"],
            failure == 1
        );
    }
    assert!(queue.claim_worker_task("worker").unwrap().is_none());
    assert_eq!(
        f.session
            .as_ref()
            .unwrap()
            .ledger
            .timestamps("synthetic-key", "m")
            .unwrap()
            .len(),
        0
    );
}

#[test]
fn stale_failure_never_exhausts_key_and_worker_shutdown_rescues_claim() {
    let f = Fixture::new();
    let session = f.session.as_ref().unwrap();
    let lease = session.lease_key().unwrap().unwrap();
    let queue = Queue::new().unwrap();
    queue
        .add("chapter", &json!(["epub", "book", "one.xhtml"]), 0, 0.0)
        .unwrap();
    queue.claim_worker_task("old").unwrap().unwrap();
    let stale = queue
        .worker_failure_claim("chapter", "old")
        .unwrap()
        .unwrap();
    queue.rescue("old", 1.0).unwrap();
    queue.claim_worker_task("new").unwrap().unwrap();
    let result = lease
        .commit_worker_failure(
            &queue,
            &stale,
            "m",
            &json!({"kind":"QUOTA_EXCEEDED"}),
            options(2.0),
        )
        .unwrap();
    assert_eq!(result["status"], "STALE_OWNER");
    assert!(session.pool.check(&lease.key).unwrap());
    let current = queue
        .worker_failure_claim("chapter", "new")
        .unwrap()
        .unwrap();
    let result = lease
        .commit_worker_failure(
            &queue,
            &current,
            "m",
            &json!({"kind":"QUOTA_EXCEEDED"}),
            options(3.0),
        )
        .unwrap();
    assert_eq!(result["status"], "WORKER_STOPPED");
    assert_eq!(result["decision"]["session_action"], "DRAIN_WORKER");
    assert_eq!(result["queue"]["rescued_tasks"], 1);
    assert_eq!(queue.history("chapter").unwrap()["total_count"], 0);
    assert_eq!(
        queue.claim_worker_task("other").unwrap().unwrap().task_id,
        "chapter"
    );
    assert!(!session.pool.check(&lease.key).unwrap());
}

#[test]
fn arbitrary_recovery_checkpoint_is_not_installed_by_failure_handler() {
    let f = Fixture::new();
    let lease = f.session.as_ref().unwrap().lease_key().unwrap().unwrap();
    let queue = Queue::new().unwrap();
    queue
        .add("chapter", &json!(["epub", "book", "one.xhtml"]), 0, 0.0)
        .unwrap();
    queue.claim_worker_task("worker").unwrap().unwrap();
    let claim = queue
        .worker_failure_claim("chapter", "worker")
        .unwrap()
        .unwrap();
    let result = lease.commit_worker_failure(
        &queue,
        &claim,
        "m",
        &json!({
            "kind":"PARTIAL_GENERATION","recovery_checkpoint":{"mode":"coverage_v2"}
        }),
        options(1.0),
    );
    assert!(matches!(result, Err(Error::InvalidConfiguration)));
    assert_eq!(queue.history("chapter").unwrap()["total_count"], 0);
    assert!(queue
        .finalization_view("chapter", "worker")
        .unwrap()
        .unwrap()
        .payload()[3]
        .is_null());
}
