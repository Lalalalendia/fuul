use super::{BoostyWorker, BoostyWorkerEvent, BoostyWorkerOutcome};
use crate::boosty_publishing::{
    controller::BoostyQueueEvent,
    profile::BoostyBrowserConfig,
    worker::model::{BoostyOperation, BoostyWorkerRequest},
};
use chrono::NaiveDateTime;
use std::{
    fs,
    sync::{
        atomic::{AtomicU64, Ordering},
        mpsc, Arc,
    },
    thread,
    time::{Duration, Instant},
};

fn next(worker: &mut BoostyWorker) -> BoostyWorkerEvent {
    let deadline = Instant::now() + Duration::from_secs(10);
    loop {
        if let Some(event) = worker.poll() {
            return event;
        }
        assert!(Instant::now() < deadline, "Boosty worker event timeout");
        thread::sleep(Duration::from_millis(2));
    }
}

#[test]
fn progress_is_polled_before_terminal_and_second_start_is_refused() {
    let mut worker = BoostyWorker::default();
    let (release, wait) = mpsc::channel();
    worker
        .start_task(move |_, events| {
            events
                .send(BoostyWorkerEvent::Queue(BoostyQueueEvent::Started {
                    total: 3,
                }))
                .unwrap();
            wait.recv_timeout(Duration::from_secs(10)).unwrap();
            Ok(BoostyWorkerOutcome::CancelledBeforeStart)
        })
        .unwrap();
    assert!(matches!(
        next(&mut worker),
        BoostyWorkerEvent::Queue(BoostyQueueEvent::Started { total: 3 })
    ));
    assert!(worker.is_running());
    assert!(worker.poll().is_none());
    assert!(worker.start_task(|_, _| unreachable!()).is_err());
    release.send(()).unwrap();
    assert!(matches!(
        next(&mut worker),
        BoostyWorkerEvent::Finished(Ok(BoostyWorkerOutcome::CancelledBeforeStart))
    ));
    assert!(!worker.is_running());
    assert!(worker.poll().is_none());
    assert!(!worker.request_stop());
}

#[test]
fn cooperative_stop_and_drop_do_not_detach_worker() {
    let mut worker = BoostyWorker::default();
    let (started, wait) = mpsc::channel();
    let exited = Arc::new(std::sync::atomic::AtomicBool::new(false));
    let marker = exited.clone();
    worker
        .start_task(move |stop, _| {
            started.send(()).unwrap();
            let deadline = Instant::now() + Duration::from_secs(10);
            while !stop.stopped() {
                assert!(Instant::now() < deadline);
                thread::sleep(Duration::from_millis(2));
            }
            marker.store(true, Ordering::Release);
            Ok(BoostyWorkerOutcome::CancelledBeforeStart)
        })
        .unwrap();
    wait.recv_timeout(Duration::from_secs(10)).unwrap();
    assert!(worker.request_stop());
    drop(worker);
    assert!(exited.load(Ordering::Acquire));
}

#[test]
fn terminal_panic_is_reported_once_and_slot_is_reusable() {
    let mut worker = BoostyWorker::default();
    worker
        .start_task(|_, _| panic!("fixture worker panic"))
        .unwrap();
    assert!(matches!(
        next(&mut worker),
        BoostyWorkerEvent::Finished(Err(_))
    ));
    assert!(!worker.is_running());
    worker
        .start_task(|_, _| Ok(BoostyWorkerOutcome::CancelledBeforeStart))
        .unwrap();
    assert!(matches!(
        next(&mut worker),
        BoostyWorkerEvent::Finished(Ok(BoostyWorkerOutcome::CancelledBeforeStart))
    ));
    assert!(worker.poll().is_none());
}

#[test]
fn native_dispatch_refuses_missing_database_without_creating_it() {
    static SERIAL: AtomicU64 = AtomicU64::new(0);
    let path = std::env::temp_dir().join(format!(
        "fuul-worker-missing-{}-{}",
        std::process::id(),
        SERIAL.fetch_add(1, Ordering::Relaxed)
    ));
    fs::create_dir(&path).unwrap();
    let db = path.join("projects.sqlite3");
    let request = BoostyWorkerRequest {
        database: db.clone(),
        browser: BoostyBrowserConfig {
            driver: path.join("no-driver"),
            chrome: None,
            profiles_root: path.clone(),
            headless: true,
        },
        operation: BoostyOperation::ManualProfile { account_id: 1 },
    };
    let mut worker = BoostyWorker::default();
    worker.start(request, || NaiveDateTime::default()).unwrap();
    assert!(matches!(
        next(&mut worker),
        BoostyWorkerEvent::Finished(Err(_))
    ));
    assert!(!db.exists());
    fs::remove_dir(&path).unwrap();
}
