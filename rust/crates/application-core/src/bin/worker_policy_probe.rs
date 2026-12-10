//! Offline JSONL adapter for original worker policy comparisons.
use fuul_application_core::worker_policy;
use serde_json::Value;
use std::io::{self, BufRead};

fn main() -> Result<(), Box<dyn std::error::Error>> {
    for line in io::stdin().lock().lines() {
        let input: Value = serde_json::from_str(&line?)?;
        let result = if input["op"] == "dispatch_strategy" {
            fuul_application_core::worker_dispatch::strategy(
                input["task"].as_str().unwrap_or(""),
                input["failures"].as_u64().unwrap_or(0),
            )
            .unwrap_or_else(|_| serde_json::json!({"error":"unknown task type"}))
        } else {
            worker_policy::decide(&input)
        };
        println!("{result}");
    }
    Ok(())
}
