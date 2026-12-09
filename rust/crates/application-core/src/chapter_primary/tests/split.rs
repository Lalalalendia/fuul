//! Offline actual EPUB + RPD ledger + queue snapshot + original output DB.
use super::super::split::{run, SplitChapter};
use super::{fixture::Fixture, Recorded};
use fuul_source_core::{chapter_pipeline, translation_atoms};
use fuul_storage_core::queue::Queue;
use serde_json::{json, Value};
use std::path::Path;

fn input(fixture: &Fixture) -> SplitChapter<'_> {
    SplitChapter {
        primary: fixture.input(),
        soft_target: 2,
        log_prefix: "chapter",
    }
}

fn next_pending(node: &Value) -> Option<&Value> {
    if node["kind"] == "branch" {
        next_pending(&node["left"]).or_else(|| next_pending(&node["right"]))
    } else if node["kind"] == "pending_leaf" {
        Some(node)
    } else {
        None
    }
}

fn reply(queue: &Queue, partial: bool) -> Value {
    let view = queue
        .finalization_view("parent", "worker")
        .unwrap()
        .unwrap();
    let node = next_pending(&view.payload()[3]["recovery_checkpoint"]["tree"]).unwrap();
    let job = node["job_id"].as_str().unwrap();
    let prepared = chapter_pipeline::prepare(
        node["source_html"].as_str().unwrap(),
        view.payload()[2].as_str().unwrap(),
        job,
    )
    .unwrap();
    let rows = translation_atoms::domain_rows(prepared["atoms"].as_array().unwrap());
    let texts = [
        "Глава первая",
        "Герой вошёл в комнату.",
        "За окном наступил вечер.",
    ];
    let offset = node["source_unit_offset"].as_u64().unwrap() as usize;
    let count = rows.len() - usize::from(partial);
    let segments = rows[..count]
        .iter()
        .enumerate()
        .map(|(i, row)| {
            json!({"job_id":job,"covers":row[1],"translation":texts[offset+i]}).to_string()
        })
        .collect::<Vec<_>>()
        .join("\n");
    if partial {
        json!({"status":"error","kind":"PARTIAL_GENERATION","reason":"MAX_TOKENS","partial_text":segments})
    } else {
        json!({"status":"ok","text":segments})
    }
}

#[tokio::test]
async fn split_paid_checkpoint_restart_and_publication_without_retranslation() {
    let fixture = Fixture::new();
    let lease = fixture
        .session
        .as_ref()
        .unwrap()
        .lease_key()
        .unwrap()
        .unwrap();
    let queue = &fixture.queue;
    let mut sender = Recorded(None);
    assert_eq!(
        run(&lease, queue, input(&fixture), &mut sender)
            .await
            .unwrap()["status"],
        "SPLIT_PENDING"
    );
    assert_eq!(fixture.count(), 0);
    sender.0 = Some(reply(queue, false));
    assert_eq!(
        run(&lease, queue, input(&fixture), &mut sender)
            .await
            .unwrap()["status"],
        "SPLIT_PENDING"
    );
    assert_eq!(fixture.count(), 1);
    let view = queue
        .finalization_view("parent", "worker")
        .unwrap()
        .unwrap();
    let epub = Path::new(view.payload()[1].as_str().unwrap());
    let snapshot = fixture.root.join("split-recovery.sqlite");
    queue.save_for_epub(&snapshot, epub).unwrap();
    let reopened = Queue::restore_for_epub(&snapshot, epub, 101.0).unwrap();
    reopened.claim("worker").unwrap().unwrap();
    assert_eq!(
        run(&lease, &reopened, input(&fixture), &mut sender)
            .await
            .unwrap()["status"],
        "SPLIT_PENDING"
    );
    assert_eq!(fixture.count(), 1);
    sender.0 = Some(reply(&reopened, false));
    assert_eq!(
        run(&lease, &reopened, input(&fixture), &mut sender)
            .await
            .unwrap()["status"],
        "SPLIT_PENDING"
    );
    assert_eq!(
        run(&lease, &reopened, input(&fixture), &mut sender)
            .await
            .unwrap()["status"],
        "SPLIT_PENDING"
    );
    let result = run(&lease, &reopened, input(&fixture), &mut sender)
        .await
        .unwrap();
    assert_eq!(result["status"], "COMPLETED");
    assert_eq!(fixture.count(), 2);
    let html = std::fs::read_to_string(
        fixture
            .project
            .join(result["relative_path"].as_str().unwrap()),
    )
    .unwrap();
    assert!(
        html.contains("Глава первая") && html.contains("Герой вошёл") && html.contains("За окном")
    );
    assert!(reopened.claim("other").unwrap().is_none());
}

#[tokio::test]
async fn split_partial_leaf_is_repaired_before_local_completion() {
    let fixture = Fixture::new();
    let lease = fixture
        .session
        .as_ref()
        .unwrap()
        .lease_key()
        .unwrap()
        .unwrap();
    let queue = &fixture.queue;
    let mut sender = Recorded(None);
    run(&lease, queue, input(&fixture), &mut sender)
        .await
        .unwrap();
    sender.0 = Some(reply(queue, true));
    run(&lease, queue, input(&fixture), &mut sender)
        .await
        .unwrap();
    let result = run(&lease, queue, input(&fixture), &mut sender)
        .await
        .unwrap();
    assert_eq!(result["status"], "DEFERRED");
    let rows = queue.claim_debts("repair", 24, 12000, 101.0).unwrap();
    assert_eq!(rows.len(), 1);
    let row = &rows[0];
    let payload = &row["payload"];
    let accepted = json!({(row["debt_id"].as_str().unwrap()):{"scope_hash":payload["scope_hash"],
        "atom_ids":payload["atom_ids"],"segments":[{"segment_id":"s","covers":payload["atom_ids"],
        "translation":"Герой вошёл в комнату."}]}});
    queue
        .complete_debts(
            "repair",
            accepted.as_object().unwrap(),
            &serde_json::Map::new(),
            102.0,
        )
        .unwrap();
    queue.claim("worker").unwrap().unwrap();
    assert_eq!(
        run(&lease, queue, input(&fixture), &mut sender)
            .await
            .unwrap()["status"],
        "SPLIT_PENDING"
    );
    assert_eq!(fixture.count(), 1);
    sender.0 = Some(reply(queue, false));
    assert_eq!(
        run(&lease, queue, input(&fixture), &mut sender)
            .await
            .unwrap()["status"],
        "SPLIT_PENDING"
    );
    assert_eq!(
        run(&lease, queue, input(&fixture), &mut sender)
            .await
            .unwrap()["status"],
        "SPLIT_PENDING"
    );
    let result = run(&lease, queue, input(&fixture), &mut sender)
        .await
        .unwrap();
    assert_eq!(result["status"], "COMPLETED");
    assert_eq!(fixture.count(), 2);
}
