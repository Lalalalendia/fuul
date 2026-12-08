use fuul_source_core::{book_text::Result, translation_render as t};
use serde_json::{json, Value};
use std::io::{self, BufRead};
fn s<'a>(v: &'a Value, k: &str) -> &'a str {
    v[k].as_str().unwrap_or("")
}
fn run(v: &Value) -> Result<Value> {
    Ok(match s(v, "op") {
        "ratio" => json!(t::sequence_ratio(s(v, "left"), s(v, "right"))),
        "contamination" => json!(t::contamination(
            s(v, "left"),
            s(v, "right"),
            s(v, "left_source"),
            s(v, "right_source"),
            v["short"].as_bool().unwrap_or(false)
        )),
        "duplicate_debts" => json!(t::duplicate_debts(&v["coverage"])),
        "render" => t::render(s(v, "marked"), &v["coverage"])?,
        "prepare_media" => {
            t::prepare_media(s(v, "html"), v["maps_only"].as_bool().unwrap_or(false))
        }
        "restore_media" => json!(t::restore_media(s(v, "html"), &v["prepared"])),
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
