use fuul_source_core::{
    book_text::Result, chapter_pipeline as p, publication_gate as g, quality as q,
};
use serde_json::{json, Value};
use std::io::{self, BufRead};
fn s<'a>(v: &'a Value, k: &str) -> &'a str {
    v[k].as_str().unwrap_or("")
}
fn a<'a>(v: &'a Value, k: &str) -> &'a [Value] {
    v[k].as_array().map(Vec::as_slice).unwrap_or(&[])
}
fn n(v: &Value, k: &str, d: i64) -> i64 {
    v[k].as_i64().unwrap_or(d)
}
fn run(v: &Value) -> Result<Value> {
    let chapters = a(v, "chapters");
    let source = s(v, "source");
    let html = s(v, "html");
    let path = s(v, "path");
    let job = s(v, "job");
    Ok(match s(v, "op") {
        "semantic_payload" => q::semantic::build_payload(
            source,
            html,
            s(v, "document"),
            a(v, "provenance"),
            &v["authority"],
        )?,
        "semantic_prompt" => json!(q::semantic::build_prompt(&v["payload"])?),
        "semantic_parse" => q::semantic::parse_response(s(v, "raw"), &v["payload"])?,
        "semantic_unavailable" => q::semantic::unavailable(s(v, "error_type"), s(v, "error")),
        "chapter" => q::chapter(&v["chapter"])?,
        "numbering" => q::numbering_fast(chapters),
        "structure" => q::structure(chapters),
        "project" => q::project(chapters, &v["cached"]),
        "run_project" => q::run_project(
            chapters,
            v["stale"].as_array().map(Vec::as_slice),
            &v["cached"],
        )?,
        "merge" => q::merge(&v["local"], &v["patch"]),
        "merge_structure" => q::merge_structure(&v["old"], &v["patch"]),
        "glossary_revision" => json!(q::glossary_revision(a(v, "glossary"))),
        "fingerprint" => q::fingerprint(s(v, "text"), s(v, "glossary_hash"), n(v, "version", 1)),
        "current" => json!(q::current(&v["qc"], &v["fingerprint"])),
        "attach" => q::attach(&v["qc"], &v["fingerprint"]),
        "strip_markers" => json!(g::strip_markers(html)),
        "validate" => json!(g::validate(source, html, path)),
        "finalize" => json!(g::finalize(source, html, path)?),
        "quoted" => json!(g::repair_quoted_boundary(html)),
        "prepare" => p::prepare(source, path, job)?,
        "finish" => p::finish(
            source,
            path,
            job,
            s(v, "source_hash"),
            s(v, "raw"),
            v.get("checkpoint").filter(|c| c.is_object()),
            a(v, "repairs"),
            n(v, "chapter_no", 1),
            s(v, "document"),
            a(v, "glossary"),
        )?,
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
