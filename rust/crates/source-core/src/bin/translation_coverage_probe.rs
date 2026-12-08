use fuul_source_core::{book_text::Result, translation_coverage as c, translation_salvage as s};
use serde_json::{json, Value};
use std::io::{self, BufRead};
fn st<'a>(v: &'a Value, k: &str) -> &'a str {
    v[k].as_str().unwrap_or("")
}
fn a<'a>(v: &'a Value, k: &str) -> &'a [Value] {
    v[k].as_array().map(Vec::as_slice).unwrap_or(&[])
}
fn strings(v: &Value, k: &str) -> Vec<String> {
    a(v, k)
        .iter()
        .filter_map(Value::as_str)
        .map(str::to_owned)
        .collect()
}
fn run(v: &Value) -> Result<Value> {
    let op = st(v, "op");
    let atoms = a(v, "atoms");
    let job = if st(v, "job").is_empty() {
        "j0"
    } else {
        st(v, "job")
    };
    let raw = st(v, "raw");
    let enforce = v["enforce"].as_bool().unwrap_or(false);
    let document = st(v, "document");
    let ids = v["ids"].as_array().map(Vec::as_slice);
    match op {
        "salvage" => return Ok(s::salvage(st(v, "text"), st(v, "source")).json()),
        "leaks" => return Ok(json!(s::leaks(st(v, "text"), st(v, "source")))),
        "multi" => return c::multi(raw, &v["jobs"], v["enforce"].as_bool().unwrap_or(true)),
        "restore" => return Ok(c::restore(&v["checkpoint"], atoms)?.json()),
        "normalize_provenance" => {
            return Ok(json!(c::normalize_provenance(
                a(v, "provenance"),
                document
            )?))
        }
        _ => {}
    }
    let mut cov = c::reconcile(raw, atoms, job, enforce)?;
    Ok(match op {
        "reconcile" => cov.json(),
        "contract" => json!([cov.complete(), cov.domain_complete()]),
        "checkpoint" => c::checkpoint(&cov),
        "rebind" => c::rebind(&cov, a(v, "expected"))?.json(),
        "assert_scope" => {
            c::assert_scope(&cov, a(v, "expected"))?;
            json!(true)
        }
        "mark" => c::mark(&cov, &strings(v, "mark"), st(v, "reason")).json(),
        "missing" => json!(c::missing_debts(&cov)?),
        "repair" => c::apply_repairs(&cov, a(v, "repairs")).json(),
        "provenance" => {
            if v["repairs"].is_array() {
                cov = c::apply_repairs(&cov, a(v, "repairs"));
            }
            json!(c::provenance(&cov, document, ids)?)
        }
        _ => return Err("unknown operation".into()),
    })
}
fn main() {
    for line in io::stdin().lock().lines() {
        let result = line
            .map_err(|e| e.into())
            .and_then(|l| serde_json::from_str::<Value>(&l).map_err(|e| e.into()))
            .and_then(|v| run(&v));
        println!(
            "{}",
            match result {
                Ok(data) => json!({"ok":true,"data":data}),
                Err(err) => json!({"ok":false,"error":err.to_string()}),
            }
        );
    }
}
