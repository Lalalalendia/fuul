//! Offline debt operations adapter; actual in-memory SQLite queue.
use fuul_storage_core::{queue::Queue, Result};
use serde_json::{json, Value};
use std::io::{self, BufRead};

fn text<'a>(v: &'a Value, name: &str) -> &'a str {
    v[name].as_str().unwrap_or("")
}

fn apply(queue: &Queue, op: &Value) -> Result<Value> {
    let id = text(op, "parent");
    let worker = text(op, "worker");
    let now = op["now"].as_f64().unwrap_or(100.0);
    match text(op, "op") {
        "add" => Ok(json!(queue.add(
            id,
            &op["payload"],
            0,
            op["sequence"].as_f64().unwrap_or(0.0)
        )?)),
        "claim" => Ok(queue
            .claim(worker)?
            .map_or(Value::Null, |v| json!({"id":v.task_id,"payload":v.payload}))),
        "defer" => Ok(json!(queue.defer_debts(
            id,
            worker,
            &op["checkpoint"],
            op["debts"].as_array().ok_or("missing debts")?,
            now
        )?)),
        "pack" => Ok(json!(queue.claim_debts(
            worker,
            op["jobs"].as_u64().unwrap_or(24) as usize,
            op["chars"].as_i64().unwrap_or(12000),
            now
        )?)),
        "release" => {
            let ids: Vec<String> = serde_json::from_value(op["ids"].clone())?;
            Ok(json!(queue.release_debts(
                worker,
                &ids,
                text(op, "error"),
                now
            )?))
        }
        "complete" => Ok(queue.complete_debts(
            worker,
            op["accepted"].as_object().ok_or("missing accepted")?,
            op["errors"].as_object().ok_or("missing errors")?,
            now,
        )?),
        "results" => queue.debt_results(id),
        _ => Err("unknown debt operation".into()),
    }
}

fn main() -> Result<()> {
    let queue = Queue::new()?;
    for line in io::stdin().lock().lines() {
        let input: Value = serde_json::from_str(&line?)?;
        println!("{}", apply(&queue, &input)?);
    }
    Ok(())
}
