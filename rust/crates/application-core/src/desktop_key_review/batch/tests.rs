use super::{plan_batch, BatchRequest};
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};

fn request() -> BatchRequest {
    BatchRequest {
        model_id: "m".into(),
        chapters: (1..=6).collect(),
        selected_keys: vec![
            "a".repeat(64),
            "b".repeat(64),
            "c".repeat(64),
            "d".repeat(64),
        ],
        max_workers: 2,
    }
}

fn row(id: &str, remaining: Value, eligible: bool) -> Value {
    json!({"key_sha256":id.repeat(64),"auth":"verified","models":{"m":{
        "remaining":remaining,"eligible":eligible,"history_pending":false
    }}})
}

fn review() -> Value {
    json!({"status":"LOCAL_KEY_REVIEW","production_authority":false,
        "keys":[row("a",json!(3),true),row("b",json!(2),true),
                row("c",Value::Null,true),row("d",json!(9),false)]})
}

#[test]
fn respects_capacity_order_and_worker_bound() {
    let request = request();
    let review = review();
    let plan = plan_batch(&request, &review).unwrap();
    assert_eq!(plan, plan_batch(&request, &review).unwrap());
    assert_eq!(plan["assigned"], 5);
    assert_eq!(plan["pending"], json!([6]));
    assert_eq!(plan["estimated_peak_workers"], 2);
    assert_eq!(plan["excluded"].as_array().unwrap().len(), 2);
    let mut counts = BTreeMap::new();
    let mut chapters = Vec::new();
    for wave in plan["waves"].as_array().unwrap() {
        let jobs = wave["assignments"].as_array().unwrap();
        assert!(jobs.len() <= request.max_workers);
        let mut seen = BTreeSet::new();
        for job in jobs {
            let hash = job["key_sha256"].as_str().unwrap();
            assert!(seen.insert(hash));
            *counts.entry(hash).or_insert(0) += 1;
            chapters.push(job["chapter_index"].as_i64().unwrap());
        }
    }
    assert_eq!(chapters, vec![1, 2, 3, 4, 5]);
    assert_eq!(counts["a".repeat(64).as_str()], 3);
    assert_eq!(counts["b".repeat(64).as_str()], 2);
}

#[test]
fn rejects_duplicate_keys_chapters_and_missing_model() {
    let mut input = request();
    input.selected_keys.push(input.selected_keys[0].clone());
    assert!(plan_batch(&input, &review()).is_err());
    let mut input = request();
    input.chapters[1] = 1;
    assert!(plan_batch(&input, &review()).is_err());
    let mut input = request();
    input.model_id = "missing".into();
    assert!(plan_batch(&input, &review()).is_err());
    let mut input = request();
    input.max_workers = 9;
    assert!(plan_batch(&input, &review()).is_err());
}

#[test]
fn no_known_capacity_never_assigns() {
    let mut input = request();
    input.selected_keys = vec!["c".repeat(64), "d".repeat(64)];
    let plan = plan_batch(&input, &review()).unwrap();
    assert_eq!(plan["assigned"], 0);
    assert_eq!(plan["pending"], json!(input.chapters));
    assert_eq!(plan["waves"], json!([]));
}
