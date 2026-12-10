use super::Fixture;
use crate::session_runtime::{SessionRuntime, WorkerDriver};
use fuul_storage_core::{quality_store::QualityStore, queue::Queue};
use serde_json::json;

mod fixture;
mod seed;

#[tokio::test]
async fn empty_translation_queue_resumes_audit_and_preserves_quota_denial() {
    let f = Fixture::new();
    let queue = fixture::registered(&f);
    let mut store = QualityStore::open(&f.0).unwrap();
    let first = store.revisions("OEBPS/one.xhtml").unwrap()[0]["revision_id"]
        .as_i64()
        .unwrap();
    store.set_quality_status(first, "accepted").unwrap();
    drop(store);
    // No real provider start: the semantic reserve is three, RPD is two.
    let session = f.session_with_rpd(2);
    let ledger = session.ledger.clone();
    let mut settings = f.settings();
    settings.allow_provider = true;
    settings.continue_audits = true;
    let result = SessionRuntime::fresh(session, queue, f.config())
        .unwrap()
        .run_project(settings)
        .await
        .unwrap();
    assert_eq!(result["status"], "EXECUTION_FINISHED");
    assert_eq!(result["work"]["tasks"]["completed"], 2);
    assert_eq!(result["workers_started"], 1);
    assert_eq!(
        result["driver_report"]["semantic_audit"]["outcomes"]["audit_unavailable"],
        1
    );
    assert_eq!(ledger.timestamps("synthetic-key", "m").unwrap().len(), 0);
    let store = QualityStore::open(&f.0).unwrap();
    assert_eq!(
        store.revisions("OEBPS/one.xhtml").unwrap()[0]["quality_status"],
        "accepted"
    );
    assert_eq!(
        store.revisions("OEBPS/two.xhtml").unwrap()[0]["quality_status"],
        "audit_unavailable"
    );
}

#[tokio::test]
async fn successful_resumed_audit_resolves_only_prior_infrastructure_warning() {
    let f = Fixture::new();
    let queue = fixture::registered(&f);
    let mut store = QualityStore::open(&f.0).unwrap();
    let revision = store.revisions("OEBPS/one.xhtml").unwrap()[0]["revision_id"]
        .as_i64()
        .unwrap();
    let other = store.revisions("OEBPS/two.xhtml").unwrap()[0]["revision_id"]
        .as_i64()
        .unwrap();
    store.set_quality_status(other, "accepted").unwrap();
    store
        .persist_semantic_audit(
            revision,
            &json!({"completed":false,"findings":[{
                "code":"SEMANTIC_AUDIT_UNAVAILABLE","severity":"warning","message":"old timeout"
            }]}),
            3.0,
        )
        .unwrap();
    store
        .add_findings(
            revision,
            &[json!({"code":"OTHER_WARNING","severity":"warning","message":"retain"})],
            3.0,
        )
        .unwrap();
    drop(store);
    let driver = fixture::driver(&f, false);
    assert!(driver.has_auxiliary_work());
    let session = f.session_with_rpd(10);
    fixture::resume_recorded(&driver, &queue, &session, revision).await;
    let store = QualityStore::open(&f.0).unwrap();
    let remaining = store.findings(revision, true).unwrap();
    assert_eq!(remaining.len(), 1);
    assert_eq!(remaining[0]["check_code"], "OTHER_WARNING");
    assert_eq!(store.findings(revision, false).unwrap().len(), 2);
    assert_eq!(
        store.revision(revision).unwrap().unwrap()["quality_status"],
        "review_required"
    );
    assert_eq!(
        session
            .ledger
            .timestamps("synthetic-key", "m")
            .unwrap()
            .len(),
        1
    );
}

#[tokio::test]
async fn recorded_repair_is_staged_without_changing_published_file_and_deduplicates() {
    let f = Fixture::new();
    let queue = fixture::registered(&f);
    let (revision, slot) = seed::seed_repair(&f);
    let driver = fixture::driver(&f, true);
    let session = f.session_with_rpd(10);
    assert_eq!(
        fixture::generate_recorded(&driver, &queue, &session, revision, &slot).await,
        "pending_verification"
    );
    assert_eq!(
        fixture::generate_recorded(&driver, &queue, &session, revision, &slot).await,
        "not_eligible"
    );
    let store = QualityStore::open(&f.0).unwrap();
    assert_eq!(store.pending_repair_ids().unwrap().len(), 1);
    assert_eq!(
        store.revision(revision).unwrap().unwrap()["quality_status"],
        "repair_pending_verify"
    );
    assert!(
        std::fs::read_to_string(f.0.join("translated/OEBPS/one_ru.xhtml"))
            .unwrap()
            .contains("Он вышел из комнаты.")
    );
    assert_eq!(
        session
            .ledger
            .timestamps("synthetic-key", "m")
            .unwrap()
            .len(),
        1
    );
    assert_eq!(queue.session_work().unwrap()["tasks"]["completed"], 2);
    let empty = Queue::new().unwrap();
    assert_eq!(empty.schedule_pending_repairs(&store, "next").unwrap(), 1);
    assert_eq!(empty.schedule_pending_repairs(&store, "next").unwrap(), 0);
}
