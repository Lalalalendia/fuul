use super::{batch_book, epub_batch, json, BatchGlossary, BatchSource, Fixture};

#[tokio::test]
async fn worker_dispatch_settles_retained_batch_without_another_request() {
    use crate::worker_dispatch::WorkerStep;
    let fixture = Fixture::new();
    let lease = fixture
        .session
        .as_ref()
        .unwrap()
        .lease_key()
        .unwrap()
        .unwrap();
    let (queue, epub) = batch_book(&fixture);
    let owned = queue.finalization_view("batch", "worker").unwrap().unwrap();
    let source = BatchSource::load(owned.payload()).unwrap();
    let prepared = epub_batch::prepare(&source.chapters).unwrap();
    let first = prepared[0]["provider_html"]
        .as_str()
        .unwrap()
        .replace("他走进房间。", "Он вошёл в комнату.");
    let raw = format!("<!-- 0 -->{first}<!-- 1 -->");
    queue.save_batch_response(&owned, &source, &raw).unwrap();
    let empty = Vec::new();
    let authority = json!({"status":"EMPTY_EXPECTED"});
    let snapshots = json!({});
    let context = BatchGlossary {
        glossary: &empty,
        versions: &empty,
        folder: "test-project",
        authority: &authority,
        snapshots: &snapshots,
        enabled: false,
        advisory_limit: 24,
    };
    let ids = vec!["done-one".into(), "done-two".into()];
    let step = |worker| {
        let mut primary = fixture.input();
        primary.publication.local.parent = "batch";
        primary.publication.local.worker = worker;
        WorkerStep {
            primary,
            epub: epub.to_str().unwrap(),
            context: &context,
            completed_ids: &ids,
            split: None,
        }
    };
    let stale = lease
        .dispatch_task_step(&queue, step("old-worker"), &mut |_| {})
        .await
        .unwrap();
    assert_eq!(stale["status"], "STALE_OWNER");
    let result = lease
        .dispatch_task_step(&queue, step("worker"), &mut |_| {})
        .await
        .unwrap();
    assert_eq!(result["status"], "BATCH_SETTLED");
    assert_eq!(result["worker_strategy"]["processor"], "EpubBatchProcessor");
    assert_eq!(result["registered"].as_array().unwrap().len(), 1);
    assert_eq!(result["failed"][0]["path"], "OEBPS/two.xhtml");
    assert_eq!(fixture.count(), 0);
    let remaining = queue.finalization_view("batch", "worker").unwrap().unwrap();
    assert_eq!(
        remaining.payload(),
        &json!(["epub", epub, "OEBPS/two.xhtml"])
    );
}
