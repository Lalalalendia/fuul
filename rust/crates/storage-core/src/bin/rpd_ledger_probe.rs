//! Disposable profile oracle adapter; never invoked against the live user's data.
use fuul_storage_core::{
    rpd_ledger::{RpdLedger, Scope},
    Result,
};
use serde_json::{json, Value};
use std::{
    io::{self, Read},
    path::PathBuf,
};

fn text<'a>(v: &'a Value, k: &str) -> &'a str {
    v[k].as_str().unwrap_or("")
}
fn n(v: &Value, k: &str) -> i64 {
    v[k].as_i64().unwrap_or(0)
}
fn f(v: &Value, k: &str) -> f64 {
    v[k].as_f64().unwrap_or(0.0)
}
fn rows<'a>(v: &'a Value, k: &str) -> &'a [Value] {
    v[k].as_array().map(Vec::as_slice).unwrap_or(&[])
}

fn run(ledger: &RpdLedger, v: &Value) -> Result<Value> {
    let models: Vec<_> = rows(v, "models")
        .iter()
        .filter_map(Value::as_str)
        .map(str::to_owned)
        .collect();
    let scope = Scope {
        key: text(v, "key"),
        provider: text(v, "provider"),
        model: text(v, "model"),
        since: f(v, "since"),
        shared_models: v["shared"]
            .as_bool()
            .unwrap_or(false)
            .then_some(models.as_slice()),
    };
    Ok(match text(v, "op") {
        "count" => json!(ledger.count_requests(&scope)?),
        "consume" => {
            json!(ledger.try_consume(&scope, n(v, "limit"), n(v, "required"), f(v, "now"))?)
        }
        "timestamps" => json!(ledger.timestamps(scope.key, scope.model)?),
        "import" => json!(ledger.import_legacy(
            scope.key,
            scope.provider,
            scope.model,
            rows(v, "records")
        )?),
        _ => return Err("unknown ledger operation".into()),
    })
}

fn main() -> Result<()> {
    let path = PathBuf::from(
        std::env::args_os()
            .nth(1)
            .ok_or("missing fixture database")?,
    );
    let mut raw = String::new();
    io::stdin().read_to_string(&mut raw)?;
    let actions: Vec<Value> = serde_json::from_str(&raw)?;
    let mut ledger = RpdLedger::open(&path)?;
    let mut output = Vec::new();
    for v in actions {
        if text(&v, "op") == "reopen" {
            drop(ledger);
            ledger = RpdLedger::open(&path)?;
            output.push(Value::Null);
        } else {
            output.push(run(&ledger, &v)?);
        }
    }
    println!("{}", json!(output));
    Ok(())
}
