//! Offline JSONL adapter for original worker policy comparisons.
use fuul_application_core::worker_policy;
use serde_json::Value;
use std::io::{self, BufRead};

fn main() -> Result<(), Box<dyn std::error::Error>> {
    for line in io::stdin().lock().lines() {
        let input: Value = serde_json::from_str(&line?)?;
        println!("{}", worker_policy::decide(&input));
    }
    Ok(())
}
