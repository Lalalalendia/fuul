use super::{dispatch, DebtDispatch, Sender};
use crate::{types::Result, Execution, KeyLease, Request, Session};
use fuul_provider_core::{
    network::Config,
    transport::{Attempt, Cancellation},
};
use fuul_storage_core::queue::Queue;
use serde_json::{json, Value};
use std::{
    collections::VecDeque,
    path::PathBuf,
    sync::atomic::{AtomicU64, Ordering},
    time::{Duration, SystemTime, UNIX_EPOCH},
};

static NEXT: AtomicU64 = AtomicU64::new(0);

struct Fixture {
    session: Option<Session>,
    path: PathBuf,
}

impl Fixture {
    fn new(cap: i64, rpd: i64) -> Self {
        let path = std::env::temp_dir().join(format!(
            "fuul-debt-dispatch-{}-{}-{}",
            std::process::id(),
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap()
                .as_nanos(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        std::fs::create_dir(&path).unwrap();
        let provider = json!({"models":{"test":{"id":"m","rpd":rpd,"rpm":0,
            "max_request_bytes":cap,"max_output_tokens":8192,"min_thinking_budget":false}}});
        let session = Session::open(
            provider,
            &json!({}),
            vec!["synthetic-key".into()],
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
            .timestamps("synthetic-key", "m")
            .unwrap()
            .len()
    }
}

impl Drop for Fixture {
    fn drop(&mut self) {
        self.session.take();
        if let Err(error) = std::fs::remove_dir_all(&self.path) {
            if !std::thread::panicking() {
                panic!("fixture cleanup: {error}");
            }
        }
    }
}

struct Recorded {
    responses: VecDeque<Value>,
}

impl Sender for Recorded {
    async fn send(&mut self, lease: &KeyLease<'_>, request: Request<'_>) -> Result<Execution> {
        lease
            .execute_with(request, |_| {
                let outcome = self
                    .responses
                    .pop_front()
                    .expect("unexpected provider start");
                async move {
                    Ok(Attempt {
                        http_status: Some(200),
                        auth_verified: true,
                        outcome,
                    })
                }
            })
            .await
    }
}

fn seed(source_len: usize) -> Queue {
    let queue = Queue::new().unwrap();
    queue
        .add("parent", &json!(["epub", "book", "chapter"]), 0, 0.0)
        .unwrap();
    queue.claim("primary").unwrap().unwrap();
    let debts: Vec<_> = ["a", "b"]
        .iter()
        .map(|id| {
            json!({"debt_id":id,"debt_kind":"missing",
        "job_id":id,"chapter_path":"chapter","payload":{"atom_ids":["1"],
            "render_domain_ids":["d"],"source_texts":["x".repeat(source_len)]}})
        })
        .collect();
    queue
        .defer_debts(
            "parent",
            "primary",
            &json!({"mode":"coverage_v2"}),
            &debts,
            1.0,
        )
        .unwrap();
    queue
}

fn response(id: &str) -> String {
    json!({"debt_id":id,"segments":[{"covers":["1"],"translation":format!("Текст {id}")}]})
        .to_string()
}

fn context(_: &Value) -> (String, String) {
    (String::new(), String::new())
}

fn input<'a>(
    settings: &'a Value,
    cancel: &'a Cancellation,
    drain: &'a Cancellation,
) -> DebtDispatch<'a> {
    DebtDispatch {
        worker: "repair",
        request: Request {
            model_id: "m",
            settings,
            role: "translation",
            cancel,
            drain,
        },
        context: &context,
    }
}

#[tokio::test]
async fn oversized_pack_splits_before_rpd_and_both_jobs_commit() {
    let fixture = Fixture::new(9500, 10);
    let queue = seed(2000);
    let lease = fixture.session().lease_key().unwrap().unwrap();
    let mut sender = Recorded {
        responses: VecDeque::from([
            json!({"status":"ok","text":response("a")}),
            json!({"status":"ok","text":response("b")}),
        ]),
    };
    let settings = json!({});
    let cancel = Cancellation::default();
    let drain = Cancellation::default();
    let report = dispatch(
        &lease,
        &queue,
        input(&settings, &cancel, &drain),
        &mut sender,
    )
    .await
    .unwrap();
    assert_eq!(report.claimed, 2);
    assert_eq!(report.splits, 1);
    assert_eq!(report.observed_attempts, 2);
    assert_eq!(fixture.count(), 2);
    assert!(report.stop.is_none());
    assert_eq!(
        queue.debt_results("parent").unwrap()["completed"]
            .as_array()
            .unwrap()
            .len(),
        2
    );
    assert_eq!(
        queue.claim("primary").unwrap().unwrap().payload[3]["recovery_checkpoint"]["finalize_only"],
        true
    );
}

#[tokio::test]
async fn partial_prefix_is_committed_and_only_tail_is_released() {
    let fixture = Fixture::new(0, 10);
    let queue = seed(5);
    let lease = fixture.session().lease_key().unwrap().unwrap();
    let mut sender = Recorded {
        responses: VecDeque::from([
            json!({"status":"error","kind":"PARTIAL_GENERATION","reason":"MAX_TOKENS",
            "partial_text":format!("{}{{\"debt_id\":\"b\",\"segments\":[",response("a"))}),
        ]),
    };
    let settings = json!({});
    let cancel = Cancellation::default();
    let drain = Cancellation::default();
    let report = dispatch(
        &lease,
        &queue,
        input(&settings, &cancel, &drain),
        &mut sender,
    )
    .await
    .unwrap();
    assert_eq!(fixture.count(), 1);
    assert_eq!(report.released, 1);
    assert_eq!(report.stop.unwrap()["reason"], "MAX_TOKENS");
    assert_eq!(
        queue.debt_results("parent").unwrap()["completed"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
    assert!(queue.claim("primary").unwrap().is_none());
    let tail = queue.claim_debts("next", 24, 12000, 10.0).unwrap();
    assert_eq!(tail.len(), 1);
    assert_eq!(tail[0]["debt_id"], "b");
    assert_eq!(tail[0]["attempts"], 1);
}

struct Stalled;

impl Sender for Stalled {
    async fn send(&mut self, lease: &KeyLease<'_>, request: Request<'_>) -> Result<Execution> {
        lease
            .execute_with(request, |_| std::future::pending())
            .await
    }
}

#[tokio::test]
async fn dropped_dispatch_returns_work_without_refunding_started_request() {
    let fixture = Fixture::new(0, 10);
    let queue = seed(5);
    let lease = fixture.session().lease_key().unwrap().unwrap();
    let settings = json!({});
    let cancel = Cancellation::default();
    let drain = Cancellation::default();
    let mut sender = Stalled;
    let work = dispatch(
        &lease,
        &queue,
        input(&settings, &cancel, &drain),
        &mut sender,
    );
    assert!(tokio::time::timeout(Duration::from_secs(2), work)
        .await
        .is_err());
    assert_eq!(fixture.count(), 1);
    let pending = queue.claim_debts("next", 24, 12000, 10.0).unwrap();
    assert_eq!(pending.len(), 2);
    assert!(pending.iter().all(|row| row["attempts"] == 0));
}
