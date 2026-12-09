//! Offline JSONL adapter for a real project-local quality database.
use fuul_storage_core::{
    quality_store::{QualityStore, Revision},
    Result,
};
use serde_json::{json, Value};
use std::{
    io::{self, BufRead},
    path::PathBuf,
};

fn text<'a>(input: &'a Value, key: &str) -> &'a str {
    input[key].as_str().unwrap_or("")
}
fn list<'a>(input: &'a Value, key: &str) -> &'a [Value] {
    input[key].as_array().map(Vec::as_slice).unwrap_or(&[])
}
fn run(store: &mut QualityStore, input: &Value) -> Result<Value> {
    let now = input["now"].as_f64().unwrap_or(100.0);
    let revision = input["revision"].as_i64().unwrap_or(0);
    Ok(match text(input, "op") {
        "source" => {
            let snapshot =
                store.register_source(text(input, "path"), text(input, "source"), now)?;
            json!([snapshot.document_id, snapshot.units])
        }
        "units" => json!(store.source_units(text(input, "document"))?),
        "record" => json!(store.record_revision(Revision {
            original_path: text(input, "path"),
            source: text(input, "source"),
            translated: text(input, "translated"),
            suffix: text(input, "suffix"),
            provider: input["provider"].as_str(),
            document: input["document"].as_str(),
            provenance: list(input, "provenance"),
            quality_status: text(input, "status"),
            now,
        })?),
        "revision" => json!(store.revision(revision)?),
        "revisions" => json!(store.revisions(text(input, "path"))?),
        "provenance" => json!(store.provenance(revision)?),
        "validate" => {
            store.validate_provenance(text(input, "document"), list(input, "provenance"))?;
            Value::Null
        }
        "status" => {
            store.set_quality_status(revision, text(input, "status"))?;
            Value::Null
        }
        "semantic_audit" => json!(store.persist_semantic_audit(revision, &input["audit"], now)?),
        "add_findings" => json!(store.add_findings(revision, list(input, "findings"), now)?),
        "findings" => json!(store.findings(revision, input["unresolved"] == true)?),
        "resolve" => {
            let ids: Vec<i64> = serde_json::from_value(input["ids"].clone())?;
            json!(store.resolve_findings(&ids, now)?)
        }
        _ => return Err("unknown quality store operation".into()),
    })
}
fn main() -> Result<()> {
    let path = PathBuf::from(std::env::args_os().nth(1).ok_or("missing project path")?);
    let mut store = QualityStore::open(&path)?;
    for line in io::stdin().lock().lines() {
        let input: Value = serde_json::from_str(&line?)?;
        let result = match run(&mut store, &input) {
            Ok(data) => json!({"ok":true,"data":data}),
            Err(_) => json!({"ok":false}),
        };
        println!("{result}");
    }
    Ok(())
}
