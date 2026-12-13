//! Exercise the exact pre-render durability barrier with a recorded provider.
use super::super::{review_primary_coverage, run_checkpointed};
use super::{fixture::Fixture, Recorded};
use fuul_storage_core::queue::Queue;
use serde_json::json;
use std::fs;

#[tokio::test]
async fn retained_partial_response_can_be_planned_without_a_provider() {
    let fixture = Fixture::new();
    let lease = fixture
        .session
        .as_ref()
        .unwrap()
        .lease_key()
        .unwrap()
        .unwrap();
    let path = fixture.root.join("primary_coverage.db");
    let epub = fixture.root.join("book.epub");
    let mut sender = Recorded(Some(json!({"status":"error","kind":"PARTIAL_GENERATION",
        "reason":"MAX_TOKENS","partial_text":fixture.response(true)})));
    let result = run_checkpointed(
        &lease,
        &fixture.queue,
        fixture.input(),
        &mut sender,
        Some(&path),
    )
    .await
    .unwrap();
    assert_eq!(result["status"], "DEFERRED");
    let bytes = fs::read(&path).unwrap();
    let restored = Queue::restore_for_epub(&path, &epub, 101.0).unwrap();
    let claim = restored.claim("worker").unwrap().unwrap();
    let checkpoint = &claim.payload[3]["recovery_checkpoint"];
    assert_eq!(checkpoint["_fuul_primary_pending"], true);
    let mut input = fixture.input().publication;
    input.local.source_hash = checkpoint["source_hash"].as_str().unwrap();
    let chapter = claim.payload[2].as_str().unwrap();
    let plan = review_primary_coverage(&restored, input, &epub, chapter, "j0").unwrap();
    assert_eq!(plan["status"], "DEFERRED");
    assert_eq!(plan["provider_starts"], 0);
    assert_eq!(plan["debt_count"], 1);
    assert!(plan["retained_segments"].as_u64().unwrap() > 0);
    assert!(plan["missing_atom_count"].as_u64().unwrap() > 0);
    assert_eq!(fixture.count(), 1);
    assert_eq!(fs::read(&path).unwrap(), bytes);
}

#[tokio::test]
async fn coverage_is_durable_before_failed_local_render() {
    let fixture = Fixture::new();
    let lease = fixture
        .session
        .as_ref()
        .unwrap()
        .lease_key()
        .unwrap()
        .unwrap();
    let path = fixture.root.join("primary_coverage.db");
    let epub = fixture.root.join("book.epub");
    let mut sender = Recorded(Some(json!({"status":"ok","text":fixture.response(false)})));
    fs::write(fixture.project.join("translation_map.json"), b"invalid").unwrap();
    assert!(run_checkpointed(
        &lease,
        &fixture.queue,
        fixture.input(),
        &mut sender,
        Some(&path),
    )
    .await
    .is_err());
    let restored = Queue::restore_for_epub(&path, &epub, 101.0).unwrap();
    let claim = restored.claim("worker").unwrap().unwrap();
    let checkpoint = &claim.payload[3]["recovery_checkpoint"];
    let mut input = fixture.input().publication;
    input.local.source_hash = checkpoint["source_hash"].as_str().unwrap();
    let plan = review_primary_coverage(
        &restored,
        input,
        &epub,
        claim.payload[2].as_str().unwrap(),
        "j0",
    )
    .unwrap();
    assert_eq!(plan["status"], "READY_FOR_LOCAL_FINALIZATION");
    assert_eq!(fixture.count(), 1);
}
