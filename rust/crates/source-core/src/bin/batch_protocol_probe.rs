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
        "prepare" => {
            let chapters: Vec<(String, String)> = serde_json::from_value(v["chapters"].clone())?;
            let prepared = epub_batch::prepare(&chapters)?;
            json!(epub_batch::combined(&prepared)?)
        }
        _ => return Err("unknown batch protocol operation".into()),
    })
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
