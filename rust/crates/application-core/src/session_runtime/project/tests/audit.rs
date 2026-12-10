use super::Fixture;
use super::super::ProjectDriver;
use crate::{
    semantic_audit::Sender,
    session_runtime::{SessionControl, WorkerContext, WorkerDriver},
    types::{Execution, Request, Result},
    KeyLease,
};
use fuul_provider_core::transport::Attempt;
use fuul_storage_core::{epub_project::{audit::AuditLocation, BatchPublication}, quality_store::QualityStore, queue::Queue};
use serde_json::{json, Value};
use std::path::Path;

struct Recorded {
    calls: usize,
    mutate: Option<std::path::PathBuf>,
}

impl Sender for Recorded {
    async fn send(&mut self, lease: &KeyLease<'_>, request: Request<'_>) -> Result<Execution> {
        assert_eq!(request.role, "semantic_audit");
        assert_eq!(request.settings["stream"], false);
        assert!(request.settings["prompt"].as_str().unwrap().contains("CANON_AUTHORITY"));
        lease.execute_with(request, |_| {
            self.calls += 1;
            if let Some(path) = self.mutate.take() {
                std::fs::write(path, "<body><p>Другая редакция.</p></body>").unwrap();
            }
            async { Ok(Attempt { http_status: Some(200), auth_verified: true,
                outcome: json!({"status":"ok","text":"{\"findings\":[]}"}) }) }
        }).await
    }
}

fn registered(f: &Fixture, driver: &ProjectDriver, queue: &Queue) -> (Value, Value) {
    let owned = queue.finalization_view("batch", "old").unwrap().unwrap();
    let context = driver.bindings().unwrap();
    let ids = ["done-a".to_string(), "done-b".to_string()];
    let result = queue.publish_paid_batch(&owned, BatchPublication {
        project: &f.0, output_directory: Path::new("translated"), suffix: "_ru.xhtml",
        provider: Some("Gemini"), overwrite: false, now: 2.0, completed_ids: &ids,
    }, &context).unwrap().unwrap();
    assert_eq!(result["status"], "BATCH_SETTLED");
    assert_eq!(result["registered"].as_array().unwrap().len(), 2);
    (owned.payload().clone(), result)
}

fn driver(f: &Fixture) -> ProjectDriver {
    let mut settings = f.settings();
    settings.allow_provider = true;
    ProjectDriver::new(&f.config(), settings).unwrap()
}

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
    let ctx = WorkerContext { worker_id:"audit-worker", lease:&lease, queue:&queue, control:&control };
    let mut recorded = Recorded {calls:0, mutate:None};
    driver.audit_after_step_with(&ctx,&payload,&result,&mut recorded).await;
    driver.audit_after_step_with(&ctx,&payload,&result,&mut recorded).await;
    assert_eq!(recorded.calls,1);
    assert_eq!(session.ledger.timestamps("synthetic-key","m").unwrap().len(),1);
    let report=driver.report();
    assert_eq!(report["semantic_audit"]["selected_revisions"],2);
    assert_eq!(report["semantic_audit"]["outcomes"]["accepted"],1);
    assert_eq!(report["semantic_audit"]["outcomes"]["audit_unavailable"],1);
    let store=QualityStore::open(&f.0).unwrap();
    assert_eq!(store.revisions("OEBPS/one.xhtml").unwrap()[0]["quality_status"],"accepted");
    assert_eq!(store.revisions("OEBPS/two.xhtml").unwrap()[0]["quality_status"],"audit_unavailable");
    assert_eq!(queue.session_work().unwrap()["tasks"]["completed"],2);
}

#[tokio::test]
async fn changed_mapped_file_rejects_paid_audit_without_retranslating() {
    let f=Fixture::new();
    let driver=driver(&f);
    let queue=f.paid_batch();
    let (payload,result)=registered(&f,&driver,&queue);
    let session=f.session_with_rpd(10);
    let lease=session.lease_key().unwrap().unwrap();
    let control=SessionControl::default();
    let ctx=WorkerContext{worker_id:"audit-worker",lease:&lease,queue:&queue,control:&control};
    let first=&result["registered"][0];
    let path=first["result"]["relative_path"].as_str().unwrap();
    let mut recorded=Recorded{calls:0,mutate:Some(f.0.join(path))};
    driver.audit_after_step_with(&ctx,&payload,&result,&mut recorded).await;
    assert_eq!(recorded.calls,2);
    assert_eq!(driver.report()["semantic_audit"]["outcomes"]["stale_revision"],1);
    let store=QualityStore::open(&f.0).unwrap();
    assert_eq!(store.revisions("OEBPS/one.xhtml").unwrap()[0]["quality_status"],"deterministic_accepted");
    assert_eq!(store.revisions("OEBPS/two.xhtml").unwrap()[0]["quality_status"],"accepted");
    assert_eq!(queue.session_work().unwrap()["tasks"]["completed"],2);
    let epub=f.0.join("book.epub");
    let location=AuditLocation{project:&f.0,output_directory:Path::new("translated"),
        epub:epub.to_str().unwrap(),chapter:"OEBPS/one.xhtml",suffix:"_ru.xhtml"};
    assert!(location.load(first["result"]["revision_id"].as_i64().unwrap()).unwrap().is_none());
}
