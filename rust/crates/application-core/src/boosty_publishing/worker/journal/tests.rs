use super::Journal;
use crate::boosty_publishing::{
    controller::{BoostyQueueEvent, BoostyQueueReport, BoostyQueueStop},
    worker::model::{BoostyOperation, BoostyWorkerEvent, BoostyWorkerOutcome},
    BoostyStage, BoostyStagePhase, BoostyTrace, PublishResult,
};
use serde_json::Value;
use std::{
    fs,
    path::PathBuf,
    sync::atomic::{AtomicU64, Ordering},
};

struct Fixture(PathBuf);
impl Fixture {
    fn new() -> Self {
        static NEXT: AtomicU64 = AtomicU64::new(0);
        let path = std::env::temp_dir().join(format!(
            "fuul-journal-test-{}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&path).unwrap();
        fs::write(path.join("projects.db"), []).unwrap();
        Self(path)
    }
}
impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

fn rows(path: &std::path::Path) -> Vec<Value> {
    fs::read_to_string(path)
        .unwrap()
        .lines()
        .map(|line| serde_json::from_str(line).unwrap())
        .collect()
}

#[test]
fn per_run_journals_are_unique_and_omit_untrusted_payloads() {
    let f = Fixture::new();
    let db = f.0.join("projects.db");
    let operation = BoostyOperation::ManualProfile { account_id: 7 };
    let mut first = Journal::start(&db, &operation).unwrap();
    let mut second = Journal::start(&db, &operation).unwrap();
    assert_ne!(first.path(), second.path());
    assert_eq!(
        first.path().parent().unwrap(),
        f.0.join("logs/boosty").canonicalize().unwrap()
    );
    first
        .progress(&BoostyWorkerEvent::ManualProfileReady)
        .unwrap();
    first
        .finish(&Err(
            "secret=credential https://example.test/private chapter text".into(),
        ))
        .unwrap();
    second
        .finish(&Ok(BoostyWorkerOutcome::CancelledBeforeStart))
        .unwrap();
    let entries = rows(first.path());
    assert_eq!(entries.len(), 3);
    assert_eq!(entries[0]["event"], "run_started");
    assert_eq!(entries[0]["account_id"], 7);
    assert_eq!(entries[1]["event"], "manual_profile_ready");
    assert_eq!(entries[2]["status"], "error");
    let data = fs::read_to_string(first.path()).unwrap();
    for forbidden in ["credential", "example.test", "chapter text", "secret"] {
        assert!(!data.contains(forbidden));
    }
    assert!(entries
        .iter()
        .all(|row| row["time"].as_str().is_some_and(|s| s.ends_with('Z'))));
    assert_eq!(rows(second.path()).len(), 2);
}

#[test]
fn queue_metadata_distinguishes_confirmed_and_unresolved_without_logging_url() {
    let f = Fixture::new();
    let mut log = Journal::start(
        &f.0.join("projects.db"),
        &BoostyOperation::ManualProfile { account_id: 7 },
    )
    .unwrap();
    log.progress(&BoostyWorkerEvent::Queue(BoostyQueueEvent::PostStarted {
        post_id: 2,
        position: 2,
        total: 3,
    }))
    .unwrap();
    log.finish(&Ok(BoostyWorkerOutcome::Queue(BoostyQueueReport {
        selected: 3,
        results: vec![(
            1,
            PublishResult::Scheduled {
                url: "https://boosty.to/owner/posts/abcdef1234".into(),
            },
        )],
        reason: BoostyQueueStop::WorkerFault { post_id: 2 },
        cleanup_warning: Some("private path".into()),
    })))
    .unwrap();
    let entries = rows(log.path());
    let last = entries.last().unwrap();
    assert_eq!(last["status"], "worker_fault");
    assert_eq!(last["uploaded"], 1);
    assert_eq!(last["remaining"], 2);
    assert_eq!(last["post_id"], 2);
    assert_eq!(last["cleanup_warning"], true);
    let data = fs::read_to_string(log.path()).unwrap();
    assert!(!data.contains("https://"));
    assert!(!data.contains("private path"));
}

#[test]
fn form_stage_entries_contain_only_typed_metadata_and_distinguish_attempt() {
    let f = Fixture::new();
    let mut log = Journal::start(
        &f.0.join("projects.db"),
        &BoostyOperation::ManualProfile { account_id: 7 },
    )
    .unwrap();
    for (stage, phase) in [
        (BoostyStage::SubmitAttempt, BoostyStagePhase::Started),
        (BoostyStage::SubmitAttempt, BoostyStagePhase::Succeeded),
        (BoostyStage::Receipt, BoostyStagePhase::Started),
        (BoostyStage::Receipt, BoostyStagePhase::Failed),
    ] {
        log.progress(&BoostyWorkerEvent::Stage(BoostyTrace {
            post_id: Some(17),
            stage,
            phase,
        }))
        .unwrap();
    }
    let entries = rows(log.path());
    assert_eq!(entries.len(), 5);
    assert_eq!(entries[1]["stage"], "submit_attempt");
    assert_eq!(entries[2]["phase"], "succeeded");
    assert_eq!(entries[4]["phase"], "failed");
    assert_eq!(entries[4]["stage"], "receipt");
    for entry in &entries[1..] {
        assert_eq!(entry["event"], "form_stage");
        assert_eq!(entry["post_id"], 17);
        assert_eq!(entry.as_object().unwrap().len(), 5);
    }
}
