use super::super::emergency::{run, EmergencyChapter};
use super::{fixture::Fixture, Recorded};
use fuul_source_core::{chapter_pipeline, translation_atoms};
use fuul_storage_core::queue::{emergency_source, AssemblyTarget, Queue};
use serde_json::{json, Value};
use std::path::Path;

mod book;

const TEXTS: [&str; 4] = [
    "Он прошёл по длинному коридору и увидел за окном деревья, которые тихо качались от ветра.",
    "Она медленно открыла дверь комнаты и услышала доносившиеся издалека незнакомые голоса.",
    "Наступили сумерки, и во всех домах маленькой деревни постепенно зажигались вечерние огни.",
    "Друзья сидели за большим столом и обстоятельно обсуждали планы на предстоящий день.",
];

fn input<'a>(fixture: &'a Fixture, id: &'a str) -> EmergencyChapter<'a> {
    let primary = fixture.input();
    EmergencyChapter {
        task_id: id,
        worker: "worker",
        request: primary.request,
        custom_prompt: primary.custom_prompt,
        glossary_context: primary.glossary_context,
        glossary: &[],
        now: 110.0,
    }
}

fn reply(payload: &Value, partial: bool) -> Value {
    let source = emergency_source(payload).unwrap();
    let prepared = chapter_pipeline::prepare(&source, payload[2].as_str().unwrap(), "j0").unwrap();
    let rows = translation_atoms::domain_rows(prepared["atoms"].as_array().unwrap());
    assert_eq!(
        rows.len(),
        2,
        "fixture must split into two source domains per child"
    );
    let offset = payload[4].as_u64().unwrap() as usize * 2;
    let count = rows.len() - usize::from(partial);
    let response = rows[..count]
        .iter()
        .enumerate()
        .map(|(i, row)| {
            json!({"job_id":"j0","covers":row[1],"translation":(TEXTS[offset+i])}).to_string()
        })
        .collect::<Vec<_>>()
        .join("\n");
    if partial {
        json!({"status":"error","kind":"PARTIAL_GENERATION","reason":"MAX_TOKENS","partial_text":response})
    } else {
        json!({"status":"ok","text":response})
    }
}

fn repair(queue: &Queue, id: &str, index: usize) {
    let rows = queue.claim_debts("repair", 24, 12000, 111.0).unwrap();
    assert_eq!(rows.len(), 1);
    let row = &rows[0];
    assert_eq!(row["parent_task_id"], id);
    let payload = &row["payload"];
    let result = json!({(row["debt_id"].as_str().unwrap()):{
        "scope_hash":payload["scope_hash"],"atom_ids":payload["atom_ids"],
        "segments":[{"segment_id":"s","covers":payload["atom_ids"],"translation":(TEXTS[index])}]
    }});
    queue
        .complete_debts(
            "repair",
            result.as_object().unwrap(),
            &serde_json::Map::new(),
            112.0,
        )
        .unwrap();
}

fn assert_assembly(fixture: &Fixture, queue: &Queue, chapter: &str) {
    let sets = queue.ready_chunk_sets().unwrap();
    assert_eq!(sets.len(), 1);
    let suffixes = json!({"gemini":"_ru.xhtml"});
    let result = queue
        .assemble_chunks(
            &sets[0],
            AssemblyTarget {
                project: &fixture.project,
                output_directory: Path::new("translated"),
                provider_suffixes: &suffixes,
                completed_id: "assembled",
                overwrite: false,
                now: 115.0,
            },
        )
        .unwrap()
        .unwrap();
    assert_eq!(result["status"], "COMPLETED");
    let html = std::fs::read_to_string(
        fixture
            .project
            .join(result["relative_path"].as_str().unwrap()),
    )
    .unwrap();
    for text in TEXTS {
        assert!(html.contains(text), "missing translated chunk text");
    }
    let map: Value = serde_json::from_slice(
        &std::fs::read(fixture.project.join("translation_map.json")).unwrap(),
    )
    .unwrap();
    assert_eq!(map[chapter]["_ru.xhtml"], result["relative_path"]);
    assert!(queue.ready_chunk_sets().unwrap().is_empty());
}

async fn finish_sibling(
    lease: &crate::KeyLease<'_>,
    queue: &Queue,
    fixture: &Fixture,
    task: &fuul_storage_core::queue::Claim,
    sender: &mut Recorded,
) {
    sender.0 = Some(reply(&task.payload, false));
    assert_eq!(
        run(lease, queue, input(fixture, &task.task_id), sender)
            .await
            .unwrap()["status"],
        "CHUNK_PAID"
    );
    assert_eq!(
        run(lease, queue, input(fixture, &task.task_id), sender)
            .await
            .unwrap()["status"],
        "CHUNK_COMPLETED"
    );
}

#[tokio::test]
async fn emergency_worker_resumes_paid_partial_and_assembles_without_primary_replay() {
    let fixture = Fixture::new();
    let lease = fixture
        .session
        .as_ref()
        .unwrap()
        .lease_key()
        .unwrap()
        .unwrap();
    let (queue, epub, chapter) = book::split_book(&fixture.root);
    let first = queue.claim("worker").unwrap().unwrap();
    let mut sender = Recorded(Some(reply(&first.payload, true)));
    assert_eq!(
        run(&lease, &queue, input(&fixture, &first.task_id), &mut sender)
            .await
            .unwrap()["status"],
        "CHUNK_PAID"
    );
    assert_eq!(fixture.count(), 1);
    let paid = queue
        .finalization_view(&first.task_id, "worker")
        .unwrap()
        .unwrap();
    assert_eq!(
        paid.payload()[8]["recovery_checkpoint"]["mode"],
        "coverage_v2"
    );
    let snapshot = fixture.root.join("emergency-queue.sqlite");
    queue.save_for_epub(&snapshot, &epub).unwrap();
    let recovered = Queue::restore_for_epub(&snapshot, &epub, 110.0).unwrap();
    // The other sibling can legitimately be scheduled before the saved
    // paid child; the test does not depend on tie ordering after restore.
    let mut resumed = recovered.claim("worker").unwrap().unwrap();
    let mut sibling_done = false;
    if resumed.task_id != first.task_id {
        finish_sibling(&lease, &recovered, &fixture, &resumed, &mut sender).await;
        sibling_done = true;
        resumed = recovered.claim("worker").unwrap().unwrap();
    }
    assert_eq!(resumed.task_id, first.task_id);
    assert_eq!(
        run(
            &lease,
            &recovered,
            input(&fixture, &resumed.task_id),
            &mut sender
        )
        .await
        .unwrap()["status"],
        "DEFERRED"
    );
    repair(
        &recovered,
        &resumed.task_id,
        first.payload[4].as_u64().unwrap() as usize * 2 + 1,
    );
    // Keep an unrelated pending sibling out of the way if it is claimed
    // first. The repair requeues its original parent with priority 1.
    while let Some(task) = recovered.claim("worker").unwrap() {
        if task.task_id == first.task_id {
            assert_eq!(
                run(
                    &lease,
                    &recovered,
                    input(&fixture, &task.task_id),
                    &mut sender
                )
                .await
                .unwrap()["status"],
                "CHUNK_COMPLETED"
            );
        } else {
            assert!(!sibling_done);
            finish_sibling(&lease, &recovered, &fixture, &task, &mut sender).await;
            sibling_done = true;
        }
    }
    assert!(sibling_done);
    assert_eq!(fixture.count(), 2);
    assert_assembly(&fixture, &recovered, &chapter);
}

#[tokio::test]
async fn invalid_emergency_source_and_provider_stop_never_create_results() {
    let fixture = Fixture::new();
    let lease = fixture
        .session
        .as_ref()
        .unwrap()
        .lease_key()
        .unwrap()
        .unwrap();
    let (queue, _, _) = book::split_book(&fixture.root);
    let claim = queue.claim("worker").unwrap().unwrap();
    let bad = Queue::new().unwrap();
    let mut payload = claim.payload.clone();
    payload[3] = json!("changed source");
    bad.add("bad", &payload, 0, 0.0).unwrap();
    bad.claim("worker").unwrap().unwrap();
    let mut sender = Recorded(None);
    assert!(run(&lease, &bad, input(&fixture, "bad"), &mut sender)
        .await
        .is_err());
    assert_eq!(fixture.count(), 0);
    sender.0 = Some(json!({"status":"error","kind":"PROVIDER_UNAVAILABLE","reason":"HTTP 503"}));
    assert_eq!(
        run(&lease, &queue, input(&fixture, &claim.task_id), &mut sender)
            .await
            .unwrap()["status"],
        "PROVIDER_STOP"
    );
    assert_eq!(fixture.count(), 1);
    let current = queue
        .finalization_view(&claim.task_id, "worker")
        .unwrap()
        .unwrap();
    assert!(current.payload()[8]["recovery_checkpoint"].is_null());
    assert!(queue.ready_chunk_sets().unwrap().is_empty());
}
