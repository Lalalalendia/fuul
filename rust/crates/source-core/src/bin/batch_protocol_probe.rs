use fuul_source_core::{book_text::Result, epub_batch};
use serde_json::{json, Value};
use std::io::{self, BufRead};

fn run(v: &Value) -> Result<Value> {
    let raw = v["raw"].as_str().unwrap_or("");
    Ok(match v["op"].as_str().unwrap_or("") {
        "sequence" => json!(epub_batch::validate_sequence(
            raw,
            v["last"].as_u64().unwrap_or(0) as usize
        )),
        "extract" => json!(epub_batch::extract(
            raw,
            v["last"].as_u64().unwrap_or(0) as usize
        )?),
        "prompt" => json!(epub_batch::build_prompt(
            raw,
            v["custom"].as_str().unwrap_or(""),
            v["glossary"].as_str().unwrap_or("")
        )?),
        "completeness" => json!(epub_batch::validate_completeness(
            v["source"].as_str().unwrap_or(""),
            raw
        )),
        "lexical" => epub_batch::lexical_probe(
            v["method"].as_str().unwrap_or(""),
            raw,
            v["target"].as_str().unwrap_or(""),
            v["plural"].as_bool().unwrap_or(true),
        ),
        "lexical_gates" => epub_batch::lexical_gates(
            v["source"].as_str().unwrap_or(""),
            raw,
            &v["compiled"],
            &v["exact"],
            v["alignment"].as_bool(),
        ),
        "context_prompt" | "context_authority" => context_prompt(v)?,
        "provenance" => json!(epub_batch::build_provenance(
            v["source"].as_str().unwrap_or(""),
            raw,
            v["document"].as_str().unwrap_or(""),
            v["units"].as_array().map(Vec::as_slice).unwrap_or(&[])
        )
        .unwrap_or_default()),
        "structure" => json!(epub_batch::validate_structure(
            v["source"].as_str().unwrap_or(""),
            raw
        )),
        "restore_document" => json!(epub_batch::restore_document(
            v["source"].as_str().unwrap_or(""),
            raw
        )?),
        "prepare" => {
            let chapters: Vec<(String, String)> = serde_json::from_value(v["chapters"].clone())?;
            let prepared = epub_batch::prepare(&chapters)?;
            json!(epub_batch::combined(&prepared)?)
        }
        _ => return Err("unknown batch protocol operation".into()),
    })
}

fn context_prompt(v: &Value) -> Result<Value> {
    use fuul_source_core::glossary_discovery::parse_object;
    let chapters: Vec<(String, String)> = serde_json::from_value(v["chapters"].clone())?;
    let glossary = parse_object(v["glossary"].as_str().unwrap_or("{}"))?;
    let versions = parse_object(v["versions"].as_str().unwrap_or("{}"))?;
    let context = epub_batch::BatchGlossary {
        glossary: &glossary,
        versions: &versions,
        folder: v["folder"].as_str().unwrap_or(""),
        authority: &v["authority"],
        snapshots: &v["snapshots"],
        enabled: v["enabled"].as_bool().unwrap_or(false),
        advisory_limit: 24,
    };
    if v["op"] == "context_authority" {
        let [(path, source)] = chapters.as_slice() else {
            return Err("single chapter required".into());
        };
        context.chapter_authority(path, source)
    } else {
        Ok(json!(context.prompt(&chapters)?))
    }
}

fn main() {
    for line in io::stdin().lock().lines() {
        let result = line
            .map_err(|e| e.into())
            .and_then(|line| serde_json::from_str::<Value>(&line).map_err(|e| e.into()))
            .and_then(|value| run(&value));
        println!(
            "{}",
            match result {
                Ok(data) => json!({"ok":true,"data":data}),
                Err(error) => json!({"ok":false,"error":error.to_string()}),
            }
        );
    }
}
