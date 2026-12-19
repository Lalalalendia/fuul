use super::{run, Sender};
use crate::{types::Result, Execution, KeyLease, Request};
use fuul_provider_core::transport::Attempt;
use fuul_storage_core::quality_store::QualityStore;
use serde_json::{json, Map, Value};
use std::fs;

mod batch;
mod book;
mod database_bridge;
mod database_recorded;
mod durable;
mod emergency;
mod fixture;
mod split;

use fixture::Fixture;

struct Recorded(Option<Value>);
impl Sender for Recorded {
    async fn send(&mut self, lease: &KeyLease<'_>, request: Request<'_>) -> Result<Execution> {
        assert!(request.settings["prompt"]
            .as_str()
            .unwrap()
            .contains("RUNTIME RENDER-DOMAIN CONTRACT"));
        assert!(request.settings["system_instruction"].is_null());
        lease
            .execute_with(request, |_| {
                let outcome = self.0.take().expect("unexpected second provider start");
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

#[tokio::test]
async fn primary_complete_and_local_retry_after_failed_map() {
    let fixture = Fixture::new();
    let lease = fixture
        .session
        .as_ref()
        .unwrap()
        .lease_key()
        .unwrap()
        .unwrap();
    let mut sender = Recorded(Some(json!({"status":"ok","text":fixture.response(false)})));
    let map = fixture.project.join("translation_map.json");
    fs::write(&map, b"invalid").unwrap();
    assert!(run(&lease, &fixture.queue, fixture.input(), &mut sender)
        .await
        .is_err());
    assert_eq!(fixture.count(), 1);
    let saved = fixture
        .queue
        .finalization_view("parent", "worker")
        .unwrap()
        .unwrap();
    assert_eq!(
        saved.payload()[3]["recovery_checkpoint"]["_fuul_primary_complete"],
        true
    );
    fs::write(&map, b"{}").unwrap();
    let result = run(&lease, &fixture.queue, fixture.input(), &mut sender)
        .await
        .unwrap();
    assert_eq!(result["status"], "COMPLETED");
    assert_eq!(fixture.count(), 1);
    let store = QualityStore::open(&fixture.project).unwrap();
    let revision = result["revision_id"].as_i64().unwrap();
    assert!(!store.provenance(revision).unwrap().is_empty());
    assert!(fixture.queue.claim("other").unwrap().is_none());
}

#[tokio::test]
async fn partial_primary_is_held_then_completed_without_new_primary_call() {
    let fixture = Fixture::new();
    let lease = fixture
        .session
        .as_ref()
        .unwrap()
        .lease_key()
        .unwrap()
        .unwrap();
    let mut sender = Recorded(Some(
        json!({"status":"error","kind":"PARTIAL_GENERATION","reason":"MAX_TOKENS",
        "partial_text":fixture.response(true)}),
    ));
    let result = run(&lease, &fixture.queue, fixture.input(), &mut sender)
        .await
        .unwrap();
    assert_eq!(result["status"], "DEFERRED");
    assert_eq!(fixture.count(), 1);
    let rows = fixture
        .queue
        .claim_debts("repair", 24, 12000, 101.0)
        .unwrap();
    assert_eq!(rows.len(), 1);
    let row = &rows[0];
    let payload = &row["payload"];
    let mut accepted = Map::new();
    accepted.insert(row["debt_id"].as_str().unwrap().to_owned(),json!({
        "scope_hash":payload["scope_hash"],"atom_ids":payload["atom_ids"],
        "segments":[{"segment_id":"s","covers":payload["atom_ids"],"translation":"Последняя часть. Герой продолжил путь."}]}));
    fixture
        .queue
        .complete_debts("repair", &accepted, &Map::new(), 102.0)
        .unwrap();
    fixture.queue.claim("worker").unwrap().unwrap();
    let result = run(&lease, &fixture.queue, fixture.input(), &mut sender)
        .await
        .unwrap();
    assert_eq!(result["status"], "COMPLETED");
    assert_eq!(fixture.count(), 1);
}

#[tokio::test]
async fn provider_stop_does_not_invent_coverage() {
    let fixture = Fixture::new();
    let lease = fixture
        .session
        .as_ref()
        .unwrap()
        .lease_key()
        .unwrap()
        .unwrap();
    let mut sender = Recorded(Some(
        json!({"status":"error","kind":"PROVIDER_UNAVAILABLE","reason":"HTTP 503"}),
    ));
    let result = run(&lease, &fixture.queue, fixture.input(), &mut sender)
        .await
        .unwrap();
    assert_eq!(result["status"], "PROVIDER_STOP");
    assert_eq!(fixture.count(), 1);
    let view = fixture
        .queue
        .finalization_view("parent", "worker")
        .unwrap()
        .unwrap();
    assert!(view.payload()[3]["recovery_checkpoint"].is_null());
    assert!(view.debts().is_empty());
}

#[tokio::test]
async fn residual_repair_round_folds_old_results_and_preserves_history() {
    let fixture = Fixture::new();
    let lease = fixture
        .session
        .as_ref()
        .unwrap()
        .lease_key()
        .unwrap()
        .unwrap();
    let mut sender = Recorded(Some(json!({"status":"error","kind":"PARTIAL_GENERATION",
        "reason":"MAX_TOKENS","partial_text":fixture.response(true)})));
    let result = run(&lease, &fixture.queue, fixture.input(), &mut sender)
        .await
        .unwrap();
    assert_eq!(result["status"], "DEFERRED");
    let rows = fixture
        .queue
        .claim_debts("repair", 24, 12000, 101.0)
        .unwrap();
    assert_eq!(rows.len(), 1);
    let first = &rows[0];
    let id = first["debt_id"].as_str().unwrap();
    let payload = &first["payload"];
    let mut accepted = Map::new();
    accepted.insert(
        id.to_owned(),
        json!({"scope_hash":payload["scope_hash"],
        "atom_ids":payload["atom_ids"],"segments":[{"segment_id":"s","covers":payload["atom_ids"],
        "translation":"Герой вошёл в комнату."}]}),
    );
    fixture
        .queue
        .complete_debts("repair", &accepted, &Map::new(), 102.0)
        .unwrap();
    fixture.queue.claim("worker").unwrap().unwrap();
    let mut input = fixture.input();
    input.publication.now = 103.0;
    let result = run(&lease, &fixture.queue, input, &mut sender)
        .await
        .unwrap();
    assert_eq!(result["status"], "DEFERRED");
    assert_eq!(result["residual"], true);
    let rows = fixture
        .queue
        .claim_debts("repair2", 24, 12000, 104.0)
        .unwrap();
    assert_eq!(rows.len(), 1);
    let second = &rows[0];
    assert_ne!(second["debt_id"], first["debt_id"]);
    assert_eq!(second["debt_kind"], "completeness");
    assert!(second["payload"]["completeness_stabilization"].is_object());
    let payload = &second["payload"];
    let ids = payload["atom_ids"].as_array().unwrap();
    assert_eq!(ids.len(), 3);
    let segments = ids.iter().enumerate().map(|(i,id)| json!({"segment_id":format!("s{i}"),
        "covers":[id],"translation":(["Глава первая","Герой вошёл в комнату.","За окном наступил вечер."][i])})).collect::<Vec<_>>();
    let mut accepted = Map::new();
    accepted.insert(
        second["debt_id"].as_str().unwrap().to_owned(),
        json!({
        "scope_hash":payload["scope_hash"],"atom_ids":payload["atom_ids"],"segments":segments}),
    );
    fixture
        .queue
        .complete_debts("repair2", &accepted, &Map::new(), 105.0)
        .unwrap();
    fixture.queue.claim("worker").unwrap().unwrap();
    let view = fixture
        .queue
        .finalization_view("parent", "worker")
        .unwrap()
        .unwrap();
    assert_eq!(
        view.payload()[3]["recovery_checkpoint"]["_fuul_applied_debts"],
        json!([id])
    );
    let result = run(&lease, &fixture.queue, fixture.input(), &mut sender)
        .await
        .unwrap();
    assert_eq!(result["status"], "COMPLETED");
    assert_eq!(
        fixture.queue.debt_results("parent").unwrap()["completed"]
            .as_array()
            .unwrap()
            .len(),
        2
    );
    assert_eq!(fixture.count(), 1);
}
