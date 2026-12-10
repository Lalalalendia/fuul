use super::Fixture;
use crate::session_runtime::{SessionControl, WorkerContext, WorkerDriver};
use fuul_storage_core::{epub_project::audit::AuditLocation, quality_store::QualityStore};
use std::path::Path;

mod fixture;
use fixture::{driver, registered, Recorded};

#[tokio::test]
async fn registered_batch_audits_each_revision_once_and_reserves_quota() {
    let f = Fixture::new();
    let driver = driver(&f);
    let queue = f.paid_batch();
    let (payload, result) = registered(&f, &driver, &queue);
    // 3 available requests: audit needs 3 reserved, charges only 1.
    // The second audit is unavailable without another provider start.
    let session = f.session_with_rpd(3);
    let lease = session.lease_key().unwrap().unwrap();
    let control = SessionControl::default();
    let ctx = WorkerContext {
        worker_id: "audit-worker",
        lease: &lease,
        queue: &queue,
        control: &control,
    };
    let mut recorded = Recorded {
        calls: 0,
        mutate: None,
    };
    driver
        .audit_after_step_with(&ctx, &payload, &result, &mut recorded)
        .await;
    driver
        .audit_after_step_with(&ctx, &payload, &result, &mut recorded)
        .await;
    assert_eq!(recorded.calls, 1);
    assert_eq!(
        session
            .ledger
            .timestamps("synthetic-key", "m")
            .unwrap()
            .len(),
        1
    );
    let report = driver.report();
    assert_eq!(report["semantic_audit"]["selected_revisions"], 2);
    assert_eq!(report["semantic_audit"]["outcomes"]["accepted"], 1);
    assert_eq!(report["semantic_audit"]["outcomes"]["audit_unavailable"], 1);
    let store = QualityStore::open(&f.0).unwrap();
    assert_eq!(
        store.revisions("OEBPS/one.xhtml").unwrap()[0]["quality_status"],
        "accepted"
    );
    assert_eq!(
        store.revisions("OEBPS/two.xhtml").unwrap()[0]["quality_status"],
        "audit_unavailable"
    );
    assert_eq!(queue.session_work().unwrap()["tasks"]["completed"], 2);
}

#[tokio::test]
async fn changed_mapped_file_rejects_paid_audit_without_retranslating() {
    let f = Fixture::new();
    let driver = driver(&f);
    let queue = f.paid_batch();
    let (payload, result) = registered(&f, &driver, &queue);
    let session = f.session_with_rpd(10);
    let lease = session.lease_key().unwrap().unwrap();
    let control = SessionControl::default();
    let ctx = WorkerContext {
        worker_id: "audit-worker",
        lease: &lease,
        queue: &queue,
        control: &control,
    };
    let first = &result["registered"][0];
    let path = first["result"]["relative_path"].as_str().unwrap();
    let mut recorded = Recorded {
        calls: 0,
        mutate: Some(f.0.join(path)),
    };
    driver
        .audit_after_step_with(&ctx, &payload, &result, &mut recorded)
        .await;
    assert_eq!(recorded.calls, 2);
    assert_eq!(
        driver.report()["semantic_audit"]["outcomes"]["stale_revision"],
        1
    );
    let store = QualityStore::open(&f.0).unwrap();
    assert_eq!(
        store.revisions("OEBPS/one.xhtml").unwrap()[0]["quality_status"],
        "deterministic_accepted"
    );
    assert_eq!(
        store.revisions("OEBPS/two.xhtml").unwrap()[0]["quality_status"],
        "accepted"
    );
    assert_eq!(queue.session_work().unwrap()["tasks"]["completed"], 2);
    let epub = f.0.join("book.epub");
    let location = AuditLocation {
        project: &f.0,
        output_directory: Path::new("translated"),
        epub: epub.to_str().unwrap(),
        chapter: "OEBPS/one.xhtml",
        suffix: "_ru.xhtml",
    };
    assert!(location
        .load(first["result"]["revision_id"].as_i64().unwrap())
        .unwrap()
        .is_none());
}
