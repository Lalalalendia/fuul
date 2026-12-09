use super::parse;
use crate::{debt_prompt, request_budget};
use serde_json::{json, Value};

fn pack() -> Value {
    let rows = [
        json!({"debt_id":"a","debt_kind":"missing","parent_task_id":"p","job_id":"j","chapter_path":"a",
            "payload":{"atom_ids":["1"],"source_texts":["原文"],"render_domain_ids":["a"]}}),
        json!({"debt_id":"b","debt_kind":"missing","parent_task_id":"q","job_id":"j","chapter_path":"b",
            "payload":{"atom_ids":["1"],"source_texts":["别的"],"render_domain_ids":["b"]}}),
    ];
    let items = rows
        .iter()
        .map(|row| request_budget::debt_item(row, 10.0).unwrap())
        .collect::<Vec<_>>();
    request_budget::pack_items(&items, &json!({}), "repair")
        .unwrap()
        .remove(0)
}

#[test]
fn partial_pack_cannot_transfer_coverage() {
    let pack = pack();
    let raw = r#"{"debt_id":"a","segments":[{"covers":["1"],"translation":"Перевод первой главы"}]}{"debt_id":"b","segments":["#;
    let result = parse(raw, &pack).unwrap();
    assert_eq!(
        result["accepted"]["a"]["segments"][0]["translation"],
        "Перевод первой главы"
    );
    assert_eq!(
        result["accepted"]["a"]["scope_hash"],
        pack["items"][0]["payload"]["scope_hash"]
    );
    assert!(result["accepted"]["b"].is_null());
    assert!(result["errors"]["b"]
        .as_str()
        .unwrap()
        .starts_with("DEBT_RESPONSE_MISSING"));
    let halves = request_budget::split_pack(&pack, "L", "R");
    assert_eq!(halves[0]["items"][0], pack["items"][0]);
    assert_eq!(halves[1]["items"][0], pack["items"][1]);
    let prompt = debt_prompt::build(&pack, "glossary", "style").unwrap();
    let data = prompt.rsplit_once("REPAIR_JOBS_JSON:\n").unwrap().1;
    let jobs: Value = serde_json::from_str(data).unwrap();
    assert_eq!(jobs[0]["debt_id"], "a");
    assert_eq!(jobs[1]["debt_id"], "b");
}

#[test]
fn incompatible_debt_kinds_have_separate_runway() {
    assert_eq!(
        request_budget::repair_runway(
            2,
            20,
            &json!({}),
            &json!({"missing":1,"alignment":1}),
            &json!({"missing":10,"alignment":10})
        ),
        2
    );
}
