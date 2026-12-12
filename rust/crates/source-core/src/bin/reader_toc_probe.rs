//! Compare offline reader metadata, TOC and page assembly against fixed evidence.
use fuul_source_core::reader_page::{assemble, parse_metadata, parse_toc, PageSnapshot};
use serde_json::{json, Value};
use std::io::{self, BufRead};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

fn strv<'a>(request: &'a Value, key: &str) -> Result<&'a str> {
    request[key]
        .as_str()
        .ok_or_else(|| format!("missing {key}").into())
}

fn pagination(request: &Value, layout: &str) -> Result<Value> {
    let items = request["pages"].as_array().ok_or("missing pages")?;
    let pages = items
        .iter()
        .map(|row| {
            Ok((
                strv(row, "url")?,
                u16::try_from(row["status"].as_u64().ok_or("missing status")?)?,
                strv(row, "html")?,
            ))
        })
        .collect::<Result<Vec<PageSnapshot<'_>>>>()?;
    Ok(
        match assemble(
            layout,
            strv(request, "url")?,
            strv(request, "title")?,
            &pages,
        ) {
            Ok(page) => json!({"title":page.title,"text":page.text,"warning":page.warning}),
            Err(reason) => json!({"error":reason}),
        },
    )
}

fn observe(request: &Value) -> Result<Value> {
    let layout = strv(request, "layout")?;
    if request["op"] == "metadata" {
        let book = parse_metadata(layout, strv(request, "html")?);
        return Ok(json!({
            "exists":book.exists(),"title":book.title,"chapter_count":book.chapter_count,
            "tags":book.tags,"status":book.status
        }));
    }
    if request["op"] == "pagination" {
        return pagination(request, layout);
    }
    Ok(
        match parse_toc(layout, "123", strv(request, "html")?, 5000) {
            Ok(rows) => json!({
                "entries":rows.into_iter().map(|row| json!({"title":row.title,"url":row.url})).collect::<Vec<_>>()
            }),
            Err(error) => json!({"error":format!("{error:?}")}),
        },
    )
}

fn main() -> Result<()> {
    for line in io::stdin().lock().lines() {
        let request: Value = serde_json::from_str(&line?)?;
        let observed = observe(&request)?;
        assert_eq!(observed, request["expected"], "{}", request["name"]);
    }
    println!("PASS offline reader oracle");
    Ok(())
}
