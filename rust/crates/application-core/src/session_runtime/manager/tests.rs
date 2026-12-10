use super::super::{
    snapshot::RuntimeConfig,
    worker::{WorkerContext, WorkerDriver, WorkerExit},
};
use super::SessionRuntime;
use crate::{types::Result, Error, Session};
use fuul_provider_core::network::Config;
use fuul_storage_core::queue::Queue;
use serde_json::json;
use std::{
    fs,
    path::PathBuf,
    sync::{
        atomic::{AtomicU64, AtomicUsize, Ordering},
        Arc,
    },
    time::Duration,
};

static NEXT: AtomicU64 = AtomicU64::new(0);

struct Fixture(PathBuf);
impl Fixture {
    fn new() -> Self {
        let root = std::env::temp_dir().join(format!(
            "fuul-runtime-{}-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&root).unwrap();
        fs::write(root.join("book.epub"), "fixture identity").unwrap();
        Self(root)
    }
    fn config(&self, id: &str) -> RuntimeConfig {
        RuntimeConfig {
            session_id: id.into(),
            project: self.0.clone(),
            epub: self.0.join("book.epub"),
            snapshot: self.0.join("queue.sqlite"),
            max_workers: 2,
            ramp_up: Duration::from_millis(1),
            monitor: Duration::from_millis(1),
            snapshot_interval: Duration::from_millis(2),
            continue_repairs: false,
        }
    }
    fn session(&self) -> Session {
        Session::open(
            json!({"models":{"test":{"id":"m","rpd":4,"rpm":0,"max_output_tokens":8192}}}),
            &json!({}),
            vec![
                "synthetic-a".into(),
                "synthetic-b".into(),
                "synthetic-c".into(),
            ],
            &self.0.join("ledger.sqlite"),
            Config::new(2, 0.0),
        )
        .unwrap()
    }
    fn queue(&self, n: usize) -> Queue {
        let queue = Queue::new().unwrap();
        for index in 0..n {
            queue
                .add(
                    &index.to_string(),
                    &json!(["epub", self.0.join("book.epub"), format!("{index}.xhtml")]),
                    0,
                    index as f64,
                )
                .unwrap();
        }
        queue
    }
    fn reopen(&self) -> Queue {
        Queue::restore_for_epub(&self.0.join("queue.sqlite"), &self.0.join("book.epub"), 5.0)
            .unwrap()
    }
}
impl Drop for Fixture {
    fn drop(&mut self) {
        if let Err(error) = fs::remove_dir_all(&self.0) {
            if !std::thread::panicking() {
                panic!("fixture cleanup: {error}");
            }
        }
    }
}

#[derive(Default)]
struct Complete {
    active: AtomicUsize,
    peak: AtomicUsize,
}
impl WorkerDriver for Complete {
    async fn run<'a>(&'a self, ctx: WorkerContext<'a>) -> Result<WorkerExit> {
        let active = self.active.fetch_add(1, Ordering::SeqCst) + 1;
        self.peak.fetch_max(active, Ordering::SeqCst);
        while !ctx.control.draining() {
            let Some(claim) = ctx.queue.claim(ctx.worker_id).map_err(|_| Error::Storage)? else {
                break;
            };
            tokio::time::sleep(Duration::from_millis(15)).await;
            if !ctx
                .queue
                .complete(&claim.task_id, ctx.worker_id, None)
                .map_err(|_| Error::Storage)?
            {
                return Err(Error::Storage);
            }
        }
        self.active.fetch_sub(1, Ordering::SeqCst);
        Ok(WorkerExit::Idle)
    }
}

#[tokio::test]
async fn bounded_parallel_workers_save_terminal_snapshot_and_resume() {
    let f = Fixture::new();
    let driver = Arc::new(Complete::default());
    let runtime = SessionRuntime::fresh(f.session(), f.queue(12), f.config("session-a")).unwrap();
    let result = runtime.run(driver.clone()).await.unwrap();
    assert_eq!(result["status"], "EXECUTION_FINISHED");
    assert_eq!(result["work"]["tasks"]["completed"], 12);
    assert_eq!(result["active_workers"], 0);
    assert_eq!(result["peak_workers"], 2);
    assert_eq!(driver.peak.load(Ordering::SeqCst), 2);
    assert_eq!(f.reopen().session_work().unwrap()["tasks"]["completed"], 12);
    assert!(SessionRuntime::fresh(f.session(), f.queue(1), f.config("other")).is_err());
    let runtime = SessionRuntime::resume(f.session(), f.config("session-b")).unwrap();
    let resumed = runtime.run(driver).await.unwrap();
    assert_eq!(resumed["workers_started"], 0);
    assert_eq!(resumed["status"], "EXECUTION_FINISHED");
}

struct Drain {
    started: tokio::sync::Notify,
}
impl WorkerDriver for Drain {
    async fn run<'a>(&'a self, ctx: WorkerContext<'a>) -> Result<WorkerExit> {
        let claim = ctx
            .queue
            .claim(ctx.worker_id)
            .map_err(|_| Error::Storage)?
            .ok_or(Error::Storage)?;
        self.started.notify_one();
        while !ctx.control.draining() {
            tokio::time::sleep(Duration::from_millis(1)).await;
        }
        assert!(!ctx.control.cancelled());
        tokio::time::sleep(Duration::from_millis(5)).await;
        assert!(ctx
            .queue
            .finalization_view(&claim.task_id, ctx.worker_id)
            .unwrap()
            .is_some());
        Ok(WorkerExit::Idle)
    }
}

#[tokio::test]
async fn graceful_drain_waits_for_worker_and_rescues_claim_before_snapshot() {
    let f = Fixture::new();
    let mut config = f.config("drain");
    config.max_workers = 1;
    let runtime = SessionRuntime::fresh(f.session(), f.queue(2), config).unwrap();
    let control = runtime.control();
    let driver = Arc::new(Drain {
        started: tokio::sync::Notify::new(),
    });
    let stop = async {
        driver.started.notified().await;
        control.drain();
    };
    let (result, ()) = tokio::join!(runtime.run(driver.clone()), stop);
    let result = result.unwrap();
    assert_eq!(result["status"], "DRAINED");
    assert_eq!(result["workers_started"], 1);
    assert_eq!(result["active_workers"], 0);
    assert_eq!(f.reopen().session_work().unwrap()["tasks"]["pending"], 2);
}

struct Rotate(AtomicUsize);
impl WorkerDriver for Rotate {
    async fn run<'a>(&'a self, ctx: WorkerContext<'a>) -> Result<WorkerExit> {
        if self.0.fetch_add(1, Ordering::SeqCst) == 0 {
            ctx.lease.exhaust()?;
            return Ok(WorkerExit::Retire);
        }
        while let Some(claim) = ctx.queue.claim(ctx.worker_id).map_err(|_| Error::Storage)? {
            ctx.queue
                .complete(&claim.task_id, ctx.worker_id, None)
                .map_err(|_| Error::Storage)?;
        }
        Ok(WorkerExit::Idle)
    }
}

#[tokio::test]
async fn exhausted_key_rotates_only_after_previous_worker_join() {
    let f = Fixture::new();
    let mut config = f.config("rotation");
    config.max_workers = 1;
    let runtime = SessionRuntime::fresh(f.session(), f.queue(3), config).unwrap();
    let result = runtime
        .run(Arc::new(Rotate(AtomicUsize::new(0))))
        .await
        .unwrap();
    assert_eq!(result["workers_started"], 2);
    assert_eq!(result["peak_workers"], 1);
    assert_eq!(result["status"], "EXECUTION_FINISHED");
}

struct Crash;
impl WorkerDriver for Crash {
    async fn run<'a>(&'a self, ctx: WorkerContext<'a>) -> Result<WorkerExit> {
        ctx.queue.claim(ctx.worker_id).unwrap().unwrap();
        panic!("synthetic worker panic");
    }
}
#[tokio::test]
async fn worker_panic_is_not_success_and_snapshot_keeps_work() {
    let f = Fixture::new();
    let mut config = f.config("crash");
    config.max_workers = 1;
    let runtime = SessionRuntime::fresh(f.session(), f.queue(1), config).unwrap();
    let result = runtime.run(Arc::new(Crash)).await.unwrap();
    assert_eq!(result["status"], "WORKER_FAILED");
    assert_eq!(result["snapshot_saved"], true);
    assert_eq!(f.reopen().session_work().unwrap()["tasks"]["pending"], 1);
}
