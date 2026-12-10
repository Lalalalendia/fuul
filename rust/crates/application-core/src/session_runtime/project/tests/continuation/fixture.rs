use super::super::Fixture;
use super::super::super::ProjectDriver;
use crate::{session_runtime::{SessionControl, WorkerContext}, types::Result, Session};
use fuul_storage_core::{epub_project::BatchPublication, quality_store::QualityStore, queue::Queue};
use serde_json::json;
use std::path::Path;

mod recorded;

pub(super) fn registered(f: &Fixture) -> Queue {
    let queue = f.paid_batch_with_first("Он вышел из комнаты.");
    let driver = driver(f,false);
    let owned = queue.finalization_view("batch","old").unwrap().unwrap();
    let ids = ["done-a".to_owned(),"done-b".to_owned()];
    let result = queue.publish_paid_batch(&owned,BatchPublication{
        project:&f.0,output_directory:Path::new("translated"),suffix:"_ru.xhtml",
        provider:Some("Gemini"),overwrite:false,now:2.0,completed_ids:&ids,
    },&driver.bindings().unwrap()).unwrap().unwrap();
    assert_eq!(result["registered"].as_array().unwrap().len(),2);
    queue
}

pub(super) fn driver(f:&Fixture,repair:bool)->ProjectDriver {
    let mut settings=f.settings();
    settings.allow_provider=true;
    settings.continue_audits=true;
    settings.targeted_repair_enabled=repair;
    ProjectDriver::new(&f.config(),settings).unwrap()
}

pub(super) fn seed_repair(f: &Fixture) -> (i64,String) {
    let mut store=QualityStore::open(&f.0).unwrap();
    let revision=store.revisions("OEBPS/one.xhtml").unwrap()[0]["revision_id"].as_i64().unwrap();
    let snapshot=store.audit_snapshot(revision).unwrap().unwrap();
    let edge=&snapshot.provenance()[0];
    let slot=edge["target_slot_id"].as_str().unwrap().to_owned();
    store.persist_semantic_audit(revision,&json!({"completed":true,"findings":[{
        "code":"SEMANTIC_ROLE_SWAP","severity":"high","message":"Обратное направление движения",
        "source_unit_id":edge["source_unit_id"],"repair_allowed":true,
        "evidence":{"finding_key":"SF_direction","target_slot_id":slot,"source_excerpt":"走进",
            "translation_excerpt":"вышел","confidence":0.99,"uncertain":false,
            "repair_allowed":true,"effective_evidence_basis":"SOURCE_EXPLICIT"}
    }]}),3.0).unwrap();
    (revision,slot)
}

pub(super) async fn resume_recorded(driver:&ProjectDriver,queue:&Queue,session:&Session,revision:i64) {
    let lease=session.lease_key().unwrap().unwrap();
    let control=SessionControl::default();
    let ctx=WorkerContext{worker_id:"resume-audit",lease:&lease,queue,control:&control};
    let mut sender=recorded::Reply::audit();
    driver.continue_audit(&ctx,"OEBPS/one.xhtml",revision,&mut sender).await;
    assert_eq!(sender.calls,1);
}

pub(super) async fn generate_recorded(driver:&ProjectDriver,queue:&Queue,session:&Session,revision:i64,slot:&str)->&'static str {
    let lease=session.lease_key().unwrap().unwrap();
    let control=SessionControl::default();
    let ctx=WorkerContext{worker_id:"repair",lease:&lease,queue,control:&control};
    let mut sender=recorded::Reply::repair(slot);
    let result:Result<&'static str>=driver.generate_repair_with(&ctx,"OEBPS/one.xhtml",revision,&mut sender).await;
    let result=result.unwrap();
    assert_eq!(sender.calls,usize::from(result=="pending_verification"));
    result
}
