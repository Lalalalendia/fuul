use super::super::super::ProjectDriver;
use super::super::Fixture;
use crate::{
    session_runtime::{SessionControl, WorkerContext},
    types::Result,
    Session,
};
use fuul_storage_core::{
    epub_project::BatchPublication, queue::Queue,
};
use std::path::Path;

mod recorded;
mod seed;
pub(super) use seed::seed_repair;

pub(super) fn registered(f: &Fixture) -> Queue {
    let queue = f.paid_batch_with_first("Он вышел из комнаты.");
    let driver = driver(f, false);
    let owned = queue.finalization_view("batch", "old").unwrap().unwrap();
    let ids = ["done-a".to_owned(), "done-b".to_owned()];
    let result = queue
        .publish_paid_batch(
            &owned,
            BatchPublication {
                project: &f.0,
                output_directory: Path::new("translated"),
                suffix: "_ru.xhtml",
                provider: Some("Gemini"),
                overwrite: false,
                now: 2.0,
                completed_ids: &ids,
            },
            &driver.bindings().unwrap(),
        )
        .unwrap()
        .unwrap();
    assert_eq!(result["registered"].as_array().unwrap().len(), 2);
    queue
}

pub(super) fn driver(f: &Fixture, repair: bool) -> ProjectDriver {
    let mut settings = f.settings();
    settings.allow_provider = true;
    settings.continue_audits = true;
    settings.targeted_repair_enabled = repair;
    ProjectDriver::new(&f.config(), settings).unwrap()
}

pub(super) async fn resume_recorded(
    driver: &ProjectDriver,
    queue: &Queue,
    session: &Session,
    revision: i64,
) {
    let lease = session.lease_key().unwrap().unwrap();
    let control = SessionControl::default();
    let ctx = WorkerContext {
        worker_id: "resume-audit",
        lease: &lease,
        queue,
        control: &control,
    };
    let mut sender = recorded::Reply::audit();
    driver
        .continue_audit(&ctx, "OEBPS/one.xhtml", revision, &mut sender)
        .await;
    assert_eq!(sender.calls, 1);
}

pub(super) async fn generate_recorded(
    driver: &ProjectDriver,
    queue: &Queue,
    session: &Session,
    revision: i64,
    slot: &str,
) -> &'static str {
    let lease = session.lease_key().unwrap().unwrap();
    let control = SessionControl::default();
    let ctx = WorkerContext {
        worker_id: "repair",
        lease: &lease,
        queue,
        control: &control,
    };
    let mut sender = recorded::Reply::repair(slot);
    let result: Result<&'static str> = driver
        .generate_repair_with(&ctx, "OEBPS/one.xhtml", revision, &mut sender)
        .await;
    let result = result.unwrap();
    assert_eq!(sender.calls, usize::from(result == "pending_verification"));
    result
}
