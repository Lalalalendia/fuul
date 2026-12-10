use super::super::{
    batch::{run, run_scoped},
    BatchChapter, Sender,
};
use super::fixture::Fixture;
use crate::{types::Result, Execution, KeyLease, Request};
use fuul_provider_core::transport::Attempt;
use fuul_source_core::epub_batch::{self, BatchGlossary};
use fuul_storage_core::queue::{BatchSource, Queue};
use serde_json::{json, Value};
use std::path::PathBuf;

struct RecordedBatch(Option<Value>);

impl Sender for RecordedBatch {
    async fn send(&mut self, lease: &KeyLease<'_>, request: Request<'_>) -> Result<Execution> {
        let prompt = request.settings["prompt"].as_str().unwrap();
        assert!(prompt.contains("<!-- 0 -->"));
        assert!(prompt.contains("<!-- 2 -->"));
        assert!(prompt.contains("TSEG_000000"));
        assert_eq!(request.settings["allow_incomplete"], false);
        lease
            .execute_with(request, |_| {
                let outcome = self.0.take().expect("unexpected second batch request");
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

fn batch_book(fixture: &Fixture) -> (Queue, PathBuf) {
    let epub = fixture.batch_epub();
    let queue = Queue::new().unwrap();
    queue
        .add(
            "batch",
            &json!(["epub_batch", epub, ["OEBPS/one.xhtml", "OEBPS/two.xhtml"]]),
            0,
            0.0,
        )
        .unwrap();
    queue.claim("worker").unwrap().unwrap();
    (queue, epub)
}

fn input<'a>(fixture: &'a Fixture, worker: &'a str) -> BatchChapter<'a> {
    BatchChapter {
        task_id: "batch",
        worker,
        request: fixture.input().request,
        custom_prompt: "{text}\n{glossary}\n{format_examples}",
        glossary_context: "",
    }
}

#[tokio::test]
async fn paid_partial_batch_reopens_without_provider_replay() {
    let fixture = Fixture::new();
    let lease = fixture
        .session
        .as_ref()
        .unwrap()
        .lease_key()
        .unwrap()
        .unwrap();
    let (queue, epub) = batch_book(&fixture);
    let mut sender = RecordedBatch(Some(json!({"status":"error","kind":"PARTIAL_GENERATION",
        "reason":"MAX_TOKENS","partial_text":"<!-- 0 --><body><p>Первая глава.</p></body><!-- 1 -->"})));
    let result = run(&lease, &queue, input(&fixture, "worker"), &mut sender)
        .await
        .unwrap();
    assert_eq!(result["status"], "BATCH_PAID");
    assert_eq!(fixture.count(), 1);
    let snapshot = fixture.root.join("batch-recovery.sqlite");
    queue.save_for_epub(&snapshot, &epub).unwrap();
    let recovered = Queue::restore_for_epub(&snapshot, &epub, 100.0).unwrap();
    recovered.claim("new-worker").unwrap().unwrap();
    let result = run(
        &lease,
        &recovered,
        input(&fixture, "new-worker"),
        &mut sender,
    )
    .await
    .unwrap();
    assert_eq!(result["status"], "BATCH_CANDIDATES");
    assert_eq!(result["attempt"]["kind"], "PARTIAL_GENERATION");
    assert_eq!(
        result["chapters"][0]["candidate_html"],
        "<body><p>Первая глава.</p></body>"
    );
    assert!(result["chapters"][1]["candidate_html"].is_null());
    assert_eq!(fixture.count(), 1);
    assert!(recovered
        .finalization_view("batch", "new-worker")
        .unwrap()
        .is_some());
}

#[tokio::test]
async fn batch_provider_stop_and_ambiguous_boundaries_do_not_complete_tasks() {
    let fixture = Fixture::new();
    let lease = fixture
        .session
        .as_ref()
        .unwrap()
        .lease_key()
        .unwrap()
        .unwrap();
    let (queue, _) = batch_book(&fixture);
    let mut sender = RecordedBatch(Some(
        json!({"status":"error","kind":"PROVIDER_UNAVAILABLE","reason":"HTTP 503"}),
    ));
    let result = run(&lease, &queue, input(&fixture, "worker"), &mut sender)
        .await
        .unwrap();
    assert_eq!(result["status"], "PROVIDER_STOP");
    let owned = queue.finalization_view("batch", "worker").unwrap().unwrap();
    assert!(owned.payload()[3]["recovery_checkpoint"].is_null());
    sender.0 = Some(json!({"status":"ok","text":"<!-- 0 -->A<!-- 0 -->B<!-- 2 -->"}));
    let result = run(&lease, &queue, input(&fixture, "worker"), &mut sender)
        .await
        .unwrap();
    assert_eq!(result["status"], "BATCH_PAID");
    let result = run(&lease, &queue, input(&fixture, "worker"), &mut sender)
        .await
        .unwrap();
    assert_eq!(result["status"], "BATCH_BOUNDARIES_INVALID");
    assert_eq!(fixture.count(), 2);
    assert!(queue
        .finalization_view("batch", "worker")
        .unwrap()
        .is_some());
}

struct ScopedSender(RecordedBatch);

impl Sender for ScopedSender {
    async fn send(&mut self, lease: &KeyLease<'_>, request: Request<'_>) -> Result<Execution> {
        let prompt = request.settings["prompt"].as_str().unwrap();
        assert!(prompt.contains("### BATCH CHAPTER 0 CONTEXT: OEBPS/one.xhtml"));
        assert!(prompt.contains("### BATCH CHAPTER 1 CONTEXT: OEBPS/two.xhtml"));
        assert!(prompt.contains("Кабинет"));
        assert!(prompt.contains("Окно"));
        self.0.send(lease, request).await
    }
}

#[tokio::test]
async fn scoped_batch_reuses_paid_response_and_blocks_only_wrong_chapter() {
    let fixture = Fixture::new();
    let lease = fixture
        .session
        .as_ref()
        .unwrap()
        .lease_key()
        .unwrap()
        .unwrap();
    let (queue, epub) = batch_book(&fixture);
    let view = queue.finalization_view("batch", "worker").unwrap().unwrap();
    let source = BatchSource::load(view.payload()).unwrap();
    let mut prepared = epub_batch::prepare(&source.chapters).unwrap();
    for (chapter, (original, target)) in prepared.iter_mut().zip([
        ("他走进房间。", "Он вошёл в комнату."),
        ("她打开窗户。", "Она открыла окно."),
    ]) {
        let html = chapter["provider_html"]
            .as_str()
            .unwrap()
            .replace(original, target);
        chapter["provider_html"] = json!(html);
    }
    let raw = epub_batch::combined(&prepared).unwrap();
    let mut sender = ScopedSender(RecordedBatch(Some(json!({"status":"ok","text":raw}))));
    let glossary = vec![
        (
            "房间".into(),
            json!({"rus":"Комната","note":"локация","enforcement":"strict"}),
        ),
        ("窗户".into(), json!({"rus":"Окно","enforcement":"strict"})),
        ("她".into(), json!({"rus":"Девушка","authority":"advisory"})),
    ];
    let versions = vec![(
        "房间".into(),
        json!([{"scope":["OEBPS/one.xhtml"],"override":{"rus":"Кабинет"}}]),
    )];
    let authority = json!({"status":"READY"});
    let snapshots = json!({});
    let context = BatchGlossary {
        glossary: &glossary,
        versions: &versions,
        folder: "test-project",
        authority: &authority,
        snapshots: &snapshots,
        enabled: false,
        advisory_limit: 24,
    };
    let first = run_scoped(
        &lease,
        &queue,
        input(&fixture, "worker"),
        Some(&context),
        &mut sender,
    )
    .await
    .unwrap();
    assert_eq!(first["status"], "BATCH_PAID");
    let snapshot = fixture.root.join("batch-scoped.sqlite");
    queue.save_for_epub(&snapshot, &epub).unwrap();
    let recovered = Queue::restore_for_epub(&snapshot, &epub, 100.0).unwrap();
    recovered.claim("new-worker").unwrap().unwrap();
    let result = run_scoped(
        &lease,
        &recovered,
        input(&fixture, "new-worker"),
        Some(&context),
        &mut sender,
    )
    .await
    .unwrap();
    assert_eq!(result["status"], "BATCH_CANDIDATES");
    assert_eq!(result["chapters"][0]["completeness"]["ok"], true);
    assert_eq!(result["chapters"][0]["terminology"]["status"], "BLOCKED");
    assert_eq!(
        result["chapters"][0]["terminology"]["findings"][0]["code"],
        "TERM_REQUIRED_MISSING"
    );
    assert!(result["chapters"][0]["restored_body"].is_null());
    assert_eq!(result["chapters"][1]["terminology"]["status"], "CHECKED");
    assert!(result["chapters"][1]["restored_body"].is_string());
    assert_eq!(result["chapters"][0]["document"]["status"], "NOT_READY");
    assert_eq!(
        result["chapters"][1]["document"]["status"],
        "MARKED_CANDIDATE"
    );
    let html = result["chapters"][1]["document"]["html"].as_str().unwrap();
    assert!(html.contains("<html"));
    assert!(html.contains("Она открыла окно."));
    assert_eq!(fixture.count(), 1);
    assert!(recovered
        .finalization_view("batch", "new-worker")
        .unwrap()
        .is_some());
}


#[tokio::test]
async fn worker_dispatch_settles_retained_batch_without_another_request() {
    use crate::worker_dispatch::WorkerStep;
    let fixture=Fixture::new();
    let lease=fixture.session.as_ref().unwrap().lease_key().unwrap().unwrap();
    let (queue,epub)=batch_book(&fixture);
    let owned=queue.finalization_view("batch","worker").unwrap().unwrap();
    let source=BatchSource::load(owned.payload()).unwrap();
    let prepared=epub_batch::prepare(&source.chapters).unwrap();
    let first=prepared[0]["provider_html"].as_str().unwrap().replace("他走进房间。","Он вошёл в комнату.");
    let raw=format!("<!-- 0 -->{first}<!-- 1 -->");
    queue.save_batch_response(&owned,&source,&raw).unwrap();
    let empty=Vec::new();
    let authority=json!({"status":"EMPTY_EXPECTED"});
    let snapshots=json!({});
    let context=BatchGlossary {
        glossary:&empty,versions:&empty,folder:"test-project",authority:&authority,
        snapshots:&snapshots,enabled:false,advisory_limit:24,
    };
    let ids=vec!["done-one".into(),"done-two".into()];
    let step=|worker| {
        let mut primary=fixture.input();
        primary.publication.local.parent="batch";
        primary.publication.local.worker=worker;
        WorkerStep {primary,epub:epub.to_str().unwrap(),context:&context,completed_ids:&ids,split:None}
    };
    let stale=lease.dispatch_task_step(&queue,step("old-worker"),&mut |_|{}).await.unwrap();
    assert_eq!(stale["status"],"STALE_OWNER");
    let result=lease.dispatch_task_step(&queue,step("worker"),&mut |_|{}).await.unwrap();
    assert_eq!(result["status"],"BATCH_SETTLED");
    assert_eq!(result["worker_strategy"]["processor"],"EpubBatchProcessor");
    assert_eq!(result["registered"].as_array().unwrap().len(),1);
    assert_eq!(result["failed"][0]["path"],"OEBPS/two.xhtml");
    assert_eq!(fixture.count(),0);
    let remaining=queue.finalization_view("batch","worker").unwrap().unwrap();
    assert_eq!(remaining.payload(),&json!(["epub",epub,"OEBPS/two.xhtml"]));
}
