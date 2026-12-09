//! Offline JSONL adapter for original session recovery policy.
use fuul_application_core::recovery_policy::{primary_units, RecoveryPolicy};
use serde_json::{json, Value};
use std::io::{self, BufRead};

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let mut policy = RecoveryPolicy::new(&Value::Null);
    for line in io::stdin().lock().lines() {
        let input: Value = serde_json::from_str(&line?)?;
        let worker = input["worker"].as_str().unwrap_or("");
        let output = match input["op"].as_str().unwrap_or("") {
            "reset" => {
                policy = RecoveryPolicy::new(&input["config"]);
                Value::Null
            }
            "progress" => json!(policy.note_progress(
                input["units"]
                    .as_i64()
                    .unwrap_or_else(|| primary_units(&input["payload"]))
            )),
            "start" => {
                policy.note_pack_started(worker, input["mode"].as_str().unwrap_or(""));
                Value::Null
            }
            "decide" => policy.decide(
                worker,
                &input["view"],
                input["remaining"].as_i64(),
                input["now"].as_f64().unwrap_or(0.0),
            ),
            _ => return Err("unknown recovery operation".into()),
        };
        println!("{output}");
    }
    Ok(())
}
