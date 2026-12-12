//! Compare the actual offline core TOC candidate with the Python site profiles.
use fuul_source_core::reader_page::parse_toc;
use serde_json::{json, Value};
use std::io::{self, BufRead};

fn main() -> Result<(), Box<dyn std::error::Error>> {
    for line in io::stdin().lock().lines() {
        let request: Value = serde_json::from_str(&line?)?;
        let layout = request["layout"].as_str().ok_or("missing layout")?;
        let html = request["html"].as_str().ok_or("missing HTML")?;
        let observed = match parse_toc(layout, "123", html, 5000) {
            Ok(rows) => json!({
                "entries":rows.into_iter().map(|row| json!({"title":row.title,"url":row.url})).collect::<Vec<_>>()
            }),
            Err(error) => json!({"error":format!("{error:?}")}),
        };
        assert_eq!(observed, request["expected"], "{}", request["name"]);
    }
    println!("PASS offline TOC oracle");
    Ok(())
}
