//! Offline integration tests: actual SQLite, shared scheduler and network
//! controller; a synthetic attempt at the transport boundary.
use super::{Error, Request, Session};
use fuul_provider_core::{
    network::Config,
    transport::{Attempt, Cancellation},
};
use serde_json::{json, Value};
use std::{
    path::PathBuf,
    sync::atomic::{AtomicU64, Ordering},
    time::{Duration, SystemTime, UNIX_EPOCH},
};

static NEXT_FIXTURE: AtomicU64 = AtomicU64::new(0);

struct Fixture {
    session: Option<Session>,
    path: PathBuf,
}

impl Fixture {
    fn new(rpd: i64, rpm: i64) -> Self {
        let provider = json!({"models":{"test":{"id":"gemini-test","rpd":rpd,"rpm":rpm,
            "max_output_tokens":100,"min_thinking_budget":false}}});
        Self::with_provider(provider, vec!["synthetic-key".into()])
    }

    fn with_provider(provider: Value, keys: Vec<String>) -> Self {
        let path = std::env::temp_dir().join(format!(
            "fuul-executor-{}-{}-{}",
            std::process::id(),
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap()
                .as_nanos(),
            NEXT_FIXTURE.fetch_add(1, Ordering::Relaxed)
        ));
        std::fs::create_dir(&path).unwrap();
        let session = Session::open(
            provider,
            &json!({}),
            keys,
            &path.join("rpd.sqlite3"),
            Config::new(2, 0.0),
        )
        .unwrap();
        Self {
            session: Some(session),
            path,
        }
    }

    fn session(&self) -> &Session {
        self.session.as_ref().unwrap()
    }

    fn count(&self) -> usize {
        self.session()
            .ledger
            .timestamps("synthetic-key", "gemini-test")
            .unwrap()
            .len()
    }
}

impl Drop for Fixture {
    fn drop(&mut self) {
        self.session.take();
        if let Err(error) = std::fs::remove_dir_all(&self.path) {
            if std::thread::panicking() {
                eprintln!("fixture cleanup after test failure: {error}");
            } else {
                panic!("fixture cleanup failed: {error}");
            }
        }
    }
}

fn request<'a>(
    settings: &'a Value,
    cancel: &'a Cancellation,
    drain: &'a Cancellation,
) -> Request<'a> {
    Request {
        model_id: "gemini-test",
        settings,
        role: "translation",
        cancel,
        drain,
    }
}

fn attempt(outcome: Value) -> Attempt {
    Attempt {
        http_status: Some(200),
        auth_verified: true,
        outcome,
    }
}

#[tokio::test]
async fn role_reserve_and_actual_charge() {
    let fixture = Fixture::new(2, 0);
    let session = fixture.session();
    let lease = session.lease_key().unwrap().unwrap();
    assert!(session.lease_key().unwrap().is_none());
    let cancel = Cancellation::default();
    let drain = Cancellation::default();
    let settings = json!({"prompt":"test"});
    let input = request(&settings, &cancel, &drain);
    let audit = Request {
        role: "semantic_audit",
        ..input
    };
    assert!(matches!(
        lease
            .execute_with(audit, |_| async { panic!("budget must block") })
            .await,
        Err(Error::Budget {
            remaining: 2,
            required: 3
        })
    ));
    assert_eq!(fixture.count(), 0);
    let repair = Request {
        role: "targeted_repair",
        ..input
    };
    let completed = lease
        .execute_with(repair, |_| async {
            Ok(attempt(json!({"status":"ok","text":"ok"})))
        })
        .await
        .unwrap();
    assert_eq!(completed.remaining_before, Some(2));
    assert_eq!(completed.remaining_after, Some(1));
    assert_eq!(fixture.count(), 1);
    assert!(matches!(
        lease
            .execute_with(repair, |_| async { panic!("reserve must block") })
            .await,
        Err(Error::Budget {
            remaining: 1,
            required: 2
        })
    ));
    drop(lease);
    assert!(session.lease_key().unwrap().is_some());
}

#[tokio::test]
async fn before_start_cancel_drain_and_invalid_envelope() {
    let fixture = Fixture::new(2, 0);
    let lease = fixture.session().lease_key().unwrap().unwrap();
    let settings = json!({"prompt":"test"});
    let cancel = Cancellation::default();
    let drain = Cancellation::default();
    let bad = json!({"max_output_tokens":101});
    let input = request(&bad, &cancel, &drain);
    assert!(matches!(
        lease
            .execute_with(input, |_| async { panic!("envelope must block") })
            .await,
        Err(Error::InvalidEnvelope)
    ));
    drain.cancel();
    let input = request(&settings, &cancel, &drain);
    assert!(matches!(
        lease
            .execute_with(input, |_| async { panic!("drain must block") })
            .await,
        Err(Error::Draining)
    ));
    cancel.cancel();
    assert!(matches!(
        lease
            .execute_with(input, |_| async { panic!("cancel must block") })
            .await,
        Err(Error::Cancelled)
    ));
    assert_eq!(fixture.count(), 0);
}

#[tokio::test]
async fn transport_outcomes_keep_charge_and_release_inflight() {
    let fixture = Fixture::new(3, 0);
    let session = fixture.session();
    let lease = session.lease_key().unwrap().unwrap();
    let settings = json!({"prompt":"test"});
    let cancel = Cancellation::default();
    let drain = Cancellation::default();
    let input = request(&settings, &cancel, &drain);
    let results = [
        json!({"status":"error","kind":"NETWORK","availability_scope":"unknown"}),
        json!({"status":"error","kind":"PARTIAL_GENERATION","network_partial":true,"partial_text":"kept"}),
        json!({"status":"error","kind":"CANCEL"}),
    ];
    for (index, result) in results.into_iter().enumerate() {
        let expected = result.clone();
        let completed = lease
            .execute_with(input, |_| async { Ok(attempt(result)) })
            .await
            .unwrap();
        assert_eq!(completed.attempt.outcome, expected);
        assert_eq!(fixture.count(), index + 1);
        assert_eq!(
            session
                .network
                .lock()
                .unwrap()
                .snapshot(session.clock.elapsed().as_secs_f64())["inflight"],
            0
        );
    }
    assert!(matches!(
        lease
            .execute_with(input, |_| async { panic!("no quota") })
            .await,
        Err(Error::Budget {
            remaining: 0,
            required: 1
        })
    ));
}

#[tokio::test]
async fn dropped_waiter_and_started_future_release_resources() {
    let fixture = Fixture::new(3, 60);
    let session = fixture.session();
    let lease = session.lease_key().unwrap().unwrap();
    let settings = json!({"prompt":"test"});
    let cancel = Cancellation::default();
    let drain = Cancellation::default();
    let input = request(&settings, &cancel, &drain);
    let (started, ready) = tokio::sync::oneshot::channel();
    let mut active = Box::pin(lease.execute_with(input, |_| async {
        started.send(()).unwrap();
        std::future::pending().await
    }));
    tokio::select! {
        _ = ready => {}
        _ = &mut active => panic!("attempt should be pending"),
    }
    assert_eq!(fixture.count(), 1);
    drop(active);
    assert_eq!(
        session
            .network
            .lock()
            .unwrap()
            .snapshot(session.clock.elapsed().as_secs_f64())["inflight"],
        0
    );
    let waiting = lease.execute_with(input, |_| async { panic!("scheduler must wait") });
    assert!(tokio::time::timeout(Duration::from_millis(100), waiting)
        .await
        .is_err());
    let now = session.clock.elapsed().as_secs_f64();
    let buckets = session.schedulers.snapshot(now).unwrap();
    assert_eq!(
        buckets.as_object().unwrap().values().next().unwrap()["queue_depth"],
        0
    );
    assert_eq!(fixture.count(), 1);
}

fn failure(kind: &str) -> Value {
    json!({"error":{"kind":kind},"payload":["epub","book","chapter"],"history":{}})
}

#[tokio::test]
async fn shared_sticky_failover_changes_actual_rpd_bucket() {
    let provider = json!({"models":{
        "primary":{"id":"gemini-test","rpd":10,"rpm":0,"max_output_tokens":100},
        "fallback":{"id":"gemini-fallback","rpd":2,"rpm":0,"max_output_tokens":100}},
        "model_failover":{"enabled":true,"provider_error_threshold":2,
        "chain":["gemini-test","gemini-fallback"]}});
    let fixture = Fixture::with_provider(provider, vec!["one".into(), "two".into()]);
    let session = fixture.session();
    let first = session.lease_key().unwrap().unwrap();
    let second = session.lease_key().unwrap().unwrap();
    let cancel = Cancellation::default();
    let drain = Cancellation::default();
    let settings = json!({"prompt":"test"});
    let input = request(&settings, &cancel, &drain);
    let initial = first
        .execute_with(input, |_| async {
            Ok(attempt(json!({"status":"ok","text":"ok"})))
        })
        .await
        .unwrap();
    assert_eq!(initial.model_id, "gemini-test");
    let unavailable = failure("PROVIDER_UNAVAILABLE");
    let one = first
        .handle_worker_failure("gemini-test", &unavailable)
        .unwrap();
    assert_eq!(one["model_failover"]["streak"], 1);
    let two = second
        .handle_worker_failure("gemini-test", &unavailable)
        .unwrap();
    assert_eq!(two["model_failover"]["switched"], true);
    let stale = first
        .handle_worker_failure("gemini-test", &unavailable)
        .unwrap();
    assert_eq!(stale["model_failover"]["stale_failure"], true);
    let completed = second
        .execute_with(input, |_| async {
            Ok(attempt(json!({"status":"ok","text":"ok"})))
        })
        .await
        .unwrap();
    assert_eq!(completed.model_id, "gemini-fallback");
    assert_eq!(completed.remaining_before, Some(2));
    assert_eq!(completed.remaining_after, Some(1));
    assert_eq!(
        session
            .ledger
            .timestamps("two", "gemini-test")
            .unwrap()
            .len(),
        0
    );
    assert_eq!(
        session
            .ledger
            .timestamps("two", "gemini-fallback")
            .unwrap()
            .len(),
        1
    );
    assert_eq!(session.model_state().unwrap()["switch_count"], 1);
    assert_eq!(
        session.model_state().unwrap()["active_model_id"],
        "gemini-fallback"
    );
}

#[test]
fn auth_quota_and_invalid_request_have_different_effects() {
    let fixture = Fixture::with_provider(
        json!({"models":{"test":{"id":"gemini-test","rpd":10}}}),
        vec!["one".into(), "two".into(), "three".into()],
    );
    let session = fixture.session();
    let first = session.lease_key().unwrap().unwrap();
    let auth = first
        .handle_worker_failure("gemini-test", &failure("AUTHENTICATION"))
        .unwrap();
    assert_eq!(auth["key_action"], "REJECT_AUTH");
    assert_eq!(auth["session_action"], "DRAIN_WORKER");
    drop(first);
    let second = session.lease_key().unwrap().unwrap();
    let quota = second
        .handle_worker_failure("gemini-test", &failure("QUOTA_EXCEEDED"))
        .unwrap();
    assert_eq!(quota["key_action"], "EXHAUST_QUOTA");
    drop(second);
    let third = session.lease_key().unwrap().unwrap();
    let config = third
        .handle_worker_failure("gemini-test", &failure("PROVIDER_REQUEST"))
        .unwrap();
    assert_eq!(config["key_action"], "KEEP");
    assert_eq!(config["session_action"], "CANCEL_SESSION");
    assert_eq!(session.pool.counts().unwrap()["exhausted"], 2);
    drop(third);
    assert_eq!(session.lease_key().unwrap().unwrap().key, "three");
}
