//! Offline debt prompt, response and runway parity adapter.
use fuul_source_core::{book_text::Result, debt_prompt, debt_response, request_budget};
use serde_json::{json, Value};
use std::io::{self, BufRead};

fn text<'a>(input: &'a Value, key: &str) -> &'a str {
    input[key].as_str().unwrap_or("")
}

fn run(input: &Value) -> Result<Value> {
    match text(input, "op") {
        "prompt" => Ok(json!(debt_prompt::build(
            &input["pack"],
            text(input, "glossary"),
            text(input, "style")
        )?)),
        "parse" => debt_response::parse(text(input, "raw"), &input["pack"]),
        "runway" => Ok(json!(request_budget::repair_runway(
            input["count"].as_i64().unwrap_or(0),
            input["chars"].as_i64().unwrap_or(0),
            &input["budget"],
            &input["kinds"],
            &input["costs"]
        ))),
        _ => Err("unknown debt wire operation".into()),
    }
}

fn main() -> Result<()> {
    for line in io::stdin().lock().lines() {
        let input: Value = serde_json::from_str(&line?)?;
        println!("{}", run(&input)?);
    }
    Ok(())
}
