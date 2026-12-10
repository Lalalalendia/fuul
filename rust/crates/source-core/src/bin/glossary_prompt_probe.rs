use fuul_source_core::{
    book_text::Result, glossary_discovery as g, glossary_enforcement as e, translation_prompt as p,
};
use serde_json::{json, Value};
use std::io::{self, BufRead};
fn s<'a>(v: &'a Value, k: &str) -> &'a str {
    v[k].as_str().unwrap_or("")
}
fn a<'a>(v: &'a Value, k: &str) -> &'a [Value] {
    v[k].as_array().map(Vec::as_slice).unwrap_or(&[])
}
fn run(v: &Value) -> Result<Value> {
    let text = s(v, "text");
    let original = s(v, "original");
    let mode = s(v, "mode");
    let glossary = a(v, "glossary");
    let docs = a(v, "documents");
    let candidates = a(v, "candidates");
    let non_terms = a(v, "non_terms");
    let settings = &v["settings"];
    let force = v["force"].as_bool().unwrap_or(false);
    let system = v["system"].as_bool().unwrap_or(false);
    Ok(match s(v, "op") {
        "raw_prompt" => json!(fuul_source_core::raw_text::prompt(
            text,
            s(v, "task_prompt"),
            s(v, "default_prompt"),
            s(v, "glossary_text")
        )?),
        "raw_response" => json!(fuul_source_core::raw_text::response(
            text,
            v["partial"] == true,
            v["network_partial"] == true
        )?),
        "visible_source" => json!(fuul_source_core::glossary_batch::visible_source(text)),
        "decode_reply" => json!(fuul_source_core::glossary_batch::decode_reply(
            text,
            v["partial"] == true,
            v["network_partial"] == true
        )?),
        "merge_occurrences" => {
            let rows: Vec<(Value, bool)> = serde_json::from_value(v["occurrences"].clone())?;
            json!(fuul_source_core::glossary_batch::merge_occurrences(&rows)?)
        }
        "key" => json!(g::source_key(original)),
        "contains" => json!(g::exact_contains(text, original)),
        "known_terms" => json!(g::known_terms(glossary, docs)),
        "known_non_terms" => json!(g::known_non_terms(non_terms, docs)),
        "discover" => json!(g::validate_discovery(
            &g::parse_object(s(v, "payload"))?,
            docs
        )),
        "partition" => json!(g::partition(candidates, glossary, non_terms)),
        "select" => json!(g::select(
            candidates,
            glossary,
            mode,
            v["limit"].as_i64().unwrap_or(0),
            non_terms
        )),
        "target" => json!(g::canonization_target(candidates)?),
        "canonize" => json!(g::validate_canonization(
            &g::parse_object(s(v, "payload"))?,
            candidates,
            force
        )),
        "merge" => json!(g::merge(a(v, "initial"), glossary, mode)),
        "normalize_enforcement" => json!(e::normalize(text)),
        "note_kind" => json!(e::note_kind(text)),
        "infer" => json!(e::infer(
            original,
            s(v, "note"),
            &v["provenance"],
            s(v, "kind"),
            s(v, "explicit")
        )),
        "promotion" => json!(e::promotion(
            &v["binding"],
            v["evidence_count"].as_i64().unwrap_or(0),
            v["confidence"].as_f64().unwrap_or(0.0)
        )),
        "format" => json!(p::safe_format_values(
            s(v, "template"),
            &g::parse_object(s(v, "args"))?
        )),
        "warnings" => json!(p::stale_prompt_warnings(
            s(v, "template"),
            text,
            s(v, "glossary_text"),
            s(v, "status")
        )),
        "discovery_prompt" => {
            p::discovery_prompt(s(v, "documents_json"), settings, glossary, system)?
        }
        "reference_format" => json!(fuul_source_core::glossary_reference::format_reference(
            glossary, text, settings
        )),
        "generation_prompt" => p::generation_prompt(
            text,
            settings,
            glossary,
            s(v, "default_prompt"),
            s(v, "formatted"),
            v["filtered_count"].as_u64().unwrap_or(0) as usize,
            system,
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
