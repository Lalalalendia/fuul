use crate::queue::Queue;
use serde_json::{json, Map, Value};

fn objects(value: Value) -> Map<String, Value> {
    value.as_object().unwrap().clone()
}

fn make_debt(id: &str, kind: &str) -> Value {
    json!({"debt_id":id,"debt_kind":kind,"job_id":id,"chapter_path":"chapter",
        "payload":{"atom_ids":[id],"source_texts":["原文"],"current_translation":"текст"}})
}

fn parent(queue: &Queue, id: &str) {
    queue.add(id, &json!(["epub", "book", id]), 0, 0.0).unwrap();
    assert_eq!(queue.claim("worker").unwrap().unwrap().task_id, id);
}

#[test]
fn same_kind_pack_and_local_finalize() {
    let queue = Queue::new().unwrap();
    parent(&queue, "p");
    let debts = [make_debt("a", "missing"), make_debt("b", "missing")];
    queue
        .defer_debts("p", "worker", &json!({"mode":"coverage_v2"}), &debts, 1.0)
        .unwrap();
    assert!(queue.claim("other").unwrap().is_none());
    let first = queue.claim_debts("repair", 1, 12000, 2.0).unwrap();
    let hash = first[0]["payload"]["scope_hash"].clone();
    let accepted = objects(json!({"a":{"scope_hash":hash,"text":"fixed"}}));
    assert_eq!(
        queue
            .complete_debts("stale", &accepted, &Map::new(), 3.0)
            .unwrap()["parents_local_finalize"],
        0
    );
    queue
        .complete_debts("repair", &accepted, &Map::new(), 3.0)
        .unwrap();
    assert!(queue.claim("worker").unwrap().is_none());
    let second = queue.claim_debts("repair", 1, 12000, 4.0).unwrap();
    assert_eq!(second[0]["closes_parent"], true);
    let invalid = objects(json!({"b":{"scope_hash":"wrong"}}));
    let report = queue
        .complete_debts("repair", &invalid, &Map::new(), 5.0)
        .unwrap();
    assert_eq!(report["parents_local_finalize"], 1);
    let claim = queue.claim("worker").unwrap().unwrap();
    assert_eq!(
        claim.payload[3]["recovery_checkpoint"]["finalize_only"],
        true
    );
    let result = queue.debt_results("p").unwrap();
    assert_eq!(result["completed"].as_array().unwrap().len(), 1);
    assert_eq!(result["failed"].as_array().unwrap().len(), 1);
}

#[test]
fn network_release_is_neutral_and_alignment_is_serial() {
    let queue = Queue::new().unwrap();
    parent(&queue, "p");
    let debts = [make_debt("a", "alignment"), make_debt("b", "alignment")];
    queue
        .defer_debts("p", "worker", &json!({}), &debts, 1.0)
        .unwrap();
    queue.claim_debts("repair", 1, 12000, 2.0).unwrap();
    assert!(queue
        .claim_debts("other", 1, 12000, 3.0)
        .unwrap()
        .is_empty());
    let ids = ["a".to_owned()];
    assert_eq!(
        queue
            .release_debts("other", &ids, "NETWORK ERROR", 3.0)
            .unwrap(),
        0
    );
    assert_eq!(
        queue
            .release_debts("repair", &ids, "HTTP 503", 4.0)
            .unwrap(),
        1
    );
    let again = queue.claim_debts("repair", 1, 12000, 5.0).unwrap();
    assert_eq!(again[0]["attempts"], 0);
    for i in 0..3 {
        queue
            .release_debts("repair", &ids, "provider invalid", 6.0 + f64::from(i))
            .unwrap();
        if i < 2 {
            queue
                .claim_debts("repair", 1, 12000, 10.0 + f64::from(i))
                .unwrap();
        }
    }
    assert_eq!(
        queue.debt_results("p").unwrap()["failed"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
    assert!(queue.claim("worker").unwrap().is_none());
}

#[test]
fn context_echo_expands_once_and_rebinds_scope() {
    let queue = Queue::new().unwrap();
    parent(&queue, "p");
    let mut debt = make_debt("a", "missing");
    debt["payload"]["missing_expansion"] = json!({"left":{"atom_ids":["left"],
        "source_texts":["左"],"target_translation":"слева"}});
    queue
        .defer_debts("p", "worker", &json!({}), &[debt], 1.0)
        .unwrap();
    let first = queue.claim_debts("repair", 1, 12000, 2.0).unwrap();
    let original = first[0]["payload"]["scope_hash"].clone();
    let errors = objects(json!({"a":"CONTEXT_ECHO: wrong"}));
    let report = queue
        .complete_debts("repair", &Map::new(), &errors, 3.0)
        .unwrap();
    assert_eq!(report["missing_window_expanded"], 1);
    let second = queue.claim_debts("repair", 1, 12000, 4.0).unwrap();
    assert_eq!(second[0]["payload"]["atom_ids"], json!(["left", "a"]));
    assert_ne!(second[0]["payload"]["scope_hash"], original);
    let report = queue
        .complete_debts("repair", &Map::new(), &errors, 5.0)
        .unwrap();
    assert_eq!(report["expanded_missing_failed"], 1);
    assert_eq!(report["parents_local_finalize"], 1);
}
