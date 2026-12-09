use crate::queue::Queue;
use serde_json::json;

#[test]
fn retry_is_atomic_once_and_does_not_remove_active_debt() {
    let queue = Queue::new().unwrap();
    queue
        .add(
            "parent",
            &json!(["epub","book","chapter",{"tag":7}]),
            0,
            0.0,
        )
        .unwrap();
    queue.claim("worker").unwrap().unwrap();
    queue.defer_debts(
        "parent", "worker", &json!({"mode":"coverage_v2"}),
        &[json!({"debt_id":"a","debt_kind":"missing","payload":{"atom_ids":["a"],"source_texts":["文"]}})],
        1.0,
    ).unwrap();
    assert_eq!(
        queue.recovery_view(false).unwrap()["summary"]["pending_count"],
        1
    );
    assert_eq!(
        queue
            .fresh_retry("parent", "worker", true, "", None, 2.0)
            .unwrap()["allowed"],
        false
    );
    queue.claim_debts("repair", 1, 12000, 2.0).unwrap();
    let empty = serde_json::Map::new();
    let errors = json!({"a":"INTERNAL_SCOPE_MISMATCH"});
    queue
        .complete_debts("repair", &empty, errors.as_object().unwrap(), 3.0)
        .unwrap();
    let claim = queue.claim("worker").unwrap().unwrap();
    assert_eq!(
        claim.payload[3]["recovery_checkpoint"]["finalize_only"],
        true
    );
    assert_eq!(
        queue
            .fresh_retry("parent", "worker", false, "", None, 4.0)
            .unwrap()["allowed"],
        false
    );
    assert_eq!(
        queue
            .fresh_retry("parent", "stale", true, "", None, 4.0)
            .unwrap()["allowed"],
        false
    );
    assert_eq!(queue.debt_results("parent").unwrap()["total"], 1);
    let result = queue
        .fresh_retry("parent", "worker", true, "", Some("VALIDATION"), 5.0)
        .unwrap();
    assert_eq!(result["allowed"], true);
    assert_eq!(result["deleted"], 1);
    assert_eq!(result["payload"][3]["tag"], 7);
    assert_eq!(queue.debt_results("parent").unwrap()["total"], 0);
    assert_eq!(queue.history("parent").unwrap()["total_count"], 1);
    let next = queue.claim("worker").unwrap().unwrap();
    assert_eq!(next.payload[3]["fresh_retry_used"], true);
    assert!(next.payload[3]["recovery_checkpoint"].is_null());
    assert_eq!(
        queue
            .fresh_retry("parent", "worker", true, "", None, 6.0)
            .unwrap()["allowed"],
        false
    );
}
