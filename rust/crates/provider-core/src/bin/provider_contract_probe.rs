//! Offline comparison adapter. Only synthetic credentials are allowed here.
use fuul_provider_core::{
    catalog::{self, Catalog},
    failover::Failover,
    failure, request, Result,
};
use serde_json::{json, Value};
use std::{
    collections::HashSet,
    io::{self, BufRead},
};

fn text<'a>(v: &'a Value, key: &str) -> &'a str {
    v[key].as_str().unwrap_or("")
}
fn rows<'a>(v: &'a Value, key: &str) -> &'a [Value] {
    v[key].as_array().map(Vec::as_slice).unwrap_or(&[])
}
fn run(v: &Value) -> Result<Value> {
    let mut catalog = Catalog::packaged()?;
    Ok(match text(v, "op") {
        "catalog" => {
            json!({"providers":catalog.providers(),"models":catalog.models(),"default":catalog::DEFAULT_MODEL})
        }
        "discovery" => {
            let mut seen = HashSet::new();
            let mut records = Vec::new();
            let mut tokens = Vec::new();
            for page in rows(v, "pages") {
                let (models, token) = catalog::discovery_page(page, &mut seen);
                records.extend(models);
                tokens.push(token.clone());
                if token.is_empty() {
                    break;
                }
            }
            json!({"records":records,"tokens":tokens})
        }
        "register" => {
            let added = catalog.register(rows(v, "records"));
            json!({"added":added,"models":catalog.models(),"gemini":catalog.providers()["gemini"]})
        }
        "request" => {
            let req = request::build(
                &v["model"],
                &v["provider"],
                &v["settings"],
                "synthetic-key-0000",
            )?;
            json!({"url":req.url,"headers":req.headers,"payload":req.payload,"timeout_seconds":req.timeout_seconds})
        }
        "failure" => failure::classify(
            v["status"].as_u64().unwrap_or(500) as u16,
            text(v, "raw"),
            text(v, "model"),
        ),
        "failover" => {
            let mut state = Failover::new(&v["policy"], text(v, "initial"));
            let mut output = Vec::new();
            for action in rows(v, "actions") {
                let worker = text(action, "worker");
                match text(action, "kind") {
                    "success" => {
                        state.success(worker);
                        output.push(Value::Null);
                    }
                    "prepare" => output.push(json!(state.active())),
                    _ => output.push(state.transient(&catalog, worker, &action["error"])),
                }
            }
            json!({"output":output,"state":state.state()})
        }
        _ => return Err("unknown operation".into()),
    })
}
fn main() -> Result<()> {
    for line in io::stdin().lock().lines() {
        let result = run(&serde_json::from_str::<Value>(&line?)?);
        println!(
            "{}",
            match result {
                Ok(data) => json!({"ok":true,"data":data}),
                Err(err) => json!({"ok":false,"error":err.to_string()}),
            }
        );
    }
    Ok(())
}
