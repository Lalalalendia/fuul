use super::fixture::Fixture;
use crate::session_runtime::SessionRuntime;
use serde_json::json;

#[tokio::test]
async fn completed_raw_results_resume_without_provider_and_scope_changes_fail() {
    let f = Fixture::new();
    let queue = f.queue();
    let settings = f.settings();
    let scope = settings.scope(&f.config()).unwrap();
    queue.bind_raw_text_session(&scope).unwrap();
    queue.claim("old").unwrap().unwrap();
    let owned = queue.finalization_view("raw", "old").unwrap().unwrap();
    assert!(queue.settle_raw_text(&owned, "Линь Юэ", false).unwrap());
    assert!(!queue.settle_raw_text(&owned, "Дубликат", false).unwrap());
    queue
        .save_for_epub(&f.config().snapshot, &f.config().epub)
        .unwrap();
    let session = f.session();
    let ledger = session.ledger.clone();
    let report = SessionRuntime::resume(session, f.config())
        .unwrap()
        .run_raw_text(settings)
        .await
        .unwrap();
    assert_eq!(report["status"], "EXECUTION_FINISHED");
    assert_eq!(report["raw_text_results"][0]["html"], "Линь Юэ");
    assert!(ledger.timestamps("synthetic-key", "m").unwrap().is_empty());
    let mut changed = f.settings();
    changed.prompt.default_prompt = "Changed {text}".into();
    assert!(SessionRuntime::resume(f.session(), f.config())
        .unwrap()
        .run_raw_text(changed)
        .await
        .is_err());
}

#[tokio::test]
async fn raw_session_rejects_mixed_tasks_before_admission() {
    let f = Fixture::new();
    let queue = f.queue();
    queue
        .add("other", &json!(["epub", "book.epub", "a.xhtml"]), 0, 1.0)
        .unwrap();
    let session = f.session();
    let ledger = session.ledger.clone();
    assert!(SessionRuntime::fresh(session, queue, f.config())
        .unwrap()
        .run_raw_text(f.settings())
        .await
        .is_err());
    assert!(ledger.timestamps("synthetic-key", "m").unwrap().is_empty());
}
