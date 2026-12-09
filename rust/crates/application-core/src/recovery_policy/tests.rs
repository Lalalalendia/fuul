use super::{primary_units, RecoveryPolicy};
use serde_json::{json, Value};

fn view(pending: i64, main: bool) -> Value {
    json!({"summary":{"pending_count":pending,"oldest_pending_created_at":100.0},"primary_active":main})
}

#[test]
fn single_safety_owner_budget_and_final_drain() {
    let policy = RecoveryPolicy::new(&json!({"enabled":true}));
    let decision = policy.decide("a", &view(240, true), Some(20), 110.0);
    assert_eq!(decision["pack_budget"], 3);
    assert_eq!(
        policy.decide("b", &view(239, true), Some(20), 110.0)["process"],
        false
    );
    policy.note_pack_started("a", "safety");
    policy.release_owner("a");
    let transferred = policy.decide("b", &view(239, true), Some(20), 110.0);
    assert_eq!(transferred["packs_used"], 1);
    assert_eq!(transferred["process"], true);
    policy.note_pack_started("b", "safety");
    policy.note_pack_started("b", "safety");
    assert_eq!(
        policy.decide("b", &view(100, true), Some(20), 110.0)["mode"],
        "deferred"
    );
    assert_eq!(
        policy.decide("b", &view(100, false), Some(20), 110.0)["mode"],
        "final"
    );
    assert_eq!(
        policy.decide("a", &view(100, false), Some(20), 110.0)["process"],
        true
    );
}

#[test]
fn progress_excludes_recovery_and_chunk() {
    assert_eq!(primary_units(&json!(["epub", "book", "chapter"])), 1);
    assert_eq!(
        primary_units(&json!(["epub","book","chapter",{"recovery_checkpoint":{}}])),
        0
    );
    assert_eq!(primary_units(&json!(["epub_chunk", "book", "chapter"])), 0);
    assert_eq!(primary_units(&json!(["epub_batch", "book", ["a", "b"]])), 2);
    let policy = RecoveryPolicy::new(&json!({"enabled":true}));
    policy.note_progress(75);
    let decision = policy.decide("a", &view(1, true), Some(1000), 110.0);
    assert_eq!(decision["pack_budget"], 12);
    assert_eq!(decision["reason"], "75 translated chapters since recovery");
}
