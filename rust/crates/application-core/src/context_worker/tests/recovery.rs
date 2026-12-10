use super::fixture::Fixture;
use fuul_storage_core::queue::context_tasks::{load_chapter_context, ContextBatch, ContextRules};
use serde_json::json;
use std::time::Duration;

#[tokio::test]
async fn saved_paid_reply_resumes_locally_through_manager() {
    let f = Fixture::new();
    let epub = f.epub();
    let authority = json!({"status":"EMPTY_EXPECTED"});
    let empty = vec![];
    let rules = ContextRules {
        project: &f.0,
        epub: &epub,
        glossary: &empty,
        versions: &empty,
        authority: &authority,
        advisory_limit: 24,
    };
    let queue = f.queue();
    queue
        .bind_context_session(epub.to_str().unwrap(), &rules.scope().unwrap())
        .unwrap();
    queue.claim("old").unwrap().unwrap();
    let owned = queue.finalization_view("batch", "old").unwrap().unwrap();
    let batch = ContextBatch::capture(&owned, rules).unwrap();
    assert!(queue
        .stage_context_reply(
            &owned,
            &batch,
            &batch.pending().unwrap(),
            r#"{"c0":{"summary":"first"},"c1":{"summary":"second"}}"#,
            false,
        )
        .unwrap()
        .is_some());
    queue.save_for_epub(&f.config().snapshot, &epub).unwrap();
    let session = f.session();
    let ledger = session.ledger.clone();
    let result = crate::session_runtime::SessionRuntime::resume(session, f.config())
        .unwrap()
        .run_context(crate::session_runtime::ContextSettings {
            model_id: "m".into(),
            request: json!({"stream":false}),
            glossary: vec![],
            versions: vec![],
            authority,
            advisory_limit: 24,
            allow_provider: false,
            retry_delay: Duration::from_millis(1),
            max_transient_retries: 3,
        })
        .await
        .unwrap();
    assert_eq!(result["status"], "EXECUTION_FINISHED");
    assert_eq!(result["work"]["tasks"]["completed"], 1);
    assert!(ledger.timestamps("synthetic-key", "m").unwrap().is_empty());
    assert_eq!(
        load_chapter_context(&f.0, "OEBPS/two.xhtml")
            .unwrap()
            .unwrap()["summary"],
        "second"
    );
}

#[test]
fn context_session_rejects_duplicate_chapters_and_changed_scope() {
    let f = Fixture::new();
    let queue = f.queue();
    let epub = f.epub();
    queue
        .bind_context_session(epub.to_str().unwrap(), "first")
        .unwrap();
    assert!(queue
        .bind_context_session(epub.to_str().unwrap(), "second")
        .is_err());
    queue
        .add(
            "duplicate",
            &json!(["chapter_context_task", epub, ["OEBPS/one.xhtml"], {}]),
            0,
            1.0,
        )
        .unwrap();
    assert!(queue
        .bind_context_session(f.epub().to_str().unwrap(), "first")
        .is_err());
}
