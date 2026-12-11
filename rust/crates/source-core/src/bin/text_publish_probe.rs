use fuul_source_core::{
    book_text::Result, publish_text as p, txt_markers as t, txt_structure::Boundary,
};
use serde_json::{json, Value};
use std::{
    io::{self, BufRead},
    path::Path,
};
fn s<'a>(v: &'a Value, k: &str) -> &'a str {
    v[k].as_str().unwrap_or("")
}
fn run(v: &Value) -> Result<Value> {
    let title = s(v, "title");
    let text = s(v, "text");
    let html = s(v, "html");
    Ok(match s(v, "op") {
        "spread" => json!(p::spread_publish_deadline(
            v["started"].as_f64().ok_or("missing start")?,
            v["slot"].as_u64().ok_or("invalid slot")? as usize,
            v["total"].as_u64().ok_or("invalid total")? as usize,
            v["duration"].as_f64().ok_or("missing duration")?,
        )?),
        "file_pairs" => json!(p::reupload::pairs(
            v["targets"].as_array().ok_or("missing targets")?,
            v["files"].as_array().ok_or("missing files")?,
            &v["assignments"]
        )?),
        "file_tail" => json!(p::reupload::trailing_positions(
            usize::try_from(v["count"].as_u64().ok_or("invalid count")?)?,
            v["assignments"].as_array().ok_or("missing assignments")?
        )),
        "file_new" => json!(p::reupload::new_rows(
            v["files"].as_array().ok_or("missing files")?,
            v["assignments"].as_array().ok_or("missing assignments")?,
            v["positions"].as_array().ok_or("missing positions")?,
            &v["options"]
        )?),
        "rulate_schedule" => json!(fuul_source_core::rulate_snapshot::parse_schedule(
            text,
            chrono::NaiveDateTime::parse_from_str(s(v, "now"), "%Y-%m-%dT%H:%M:%S")?
        )),
        "rulate_lifecycle" => json!(fuul_source_core::rulate_snapshot::lifecycle(text)),
        "rulate_structure" => fuul_source_core::rulate_snapshot::inspect(html),
        "rulate_snapshot" => fuul_source_core::rulate_snapshot::normalize(
            &v["snapshot"],
            v["book"].as_i64().ok_or("missing book")?,
            chrono::NaiveDateTime::parse_from_str(s(v, "now"), "%Y-%m-%dT%H:%M:%S")?,
        )?,
        "ad_block" => json!(fuul_source_core::advertising::build(
            v["projects"].as_array().ok_or("missing projects")?,
            s(v, "seed"),
            v["limit"].as_i64().unwrap_or(4)
        )?),
        "ad_reason" => json!(fuul_source_core::advertising::pool_reason(
            &v["project"],
            s(v, "mode"),
            v["minimum"].as_i64().unwrap_or(0),
            v["require_cover"].as_bool().unwrap_or(true)
        )),
        "ad_marker" => json!(fuul_source_core::advertising::looks_like_ad(html)),
        "boosty_snapshot" => json!(fuul_source_core::boosty::rulate_ready_chapters(
            v["rows"].as_array().ok_or("rows")?,
            v["start"].as_i64().ok_or("start")?
        )?),
        "boosty_block" => json!(fuul_source_core::boosty::build_block(
            &v["row"],
            v["source"].as_i64().ok_or("source")?
        )?),
        "boosty_plan" => json!(fuul_source_core::boosty::build_plan(
            &serde_json::from_value(v["settings"].clone())?,
            v["rows"].as_array().ok_or("rows")?
        )?),
        "boosty_title" => json!(fuul_source_core::boosty::fit_title(
            title,
            v["limit"].as_u64().ok_or("limit")? as usize
        )?),
        "boosty_lines" => json!(fuul_source_core::boosty::normalized_lines(text)),
        "boosty_tag" => json!(fuul_source_core::boosty::tag(title)?),
        "boosty_url" => json!(fuul_source_core::boosty::canonical_url(
            s(v, "url"),
            s(v, "slug")
        )?),
        "number" => json!(t::number(title)),
        "renumber" => json!(t::replace_number(title, v["number"].as_i64().unwrap_or(1))),
        "discover" => json!(t::discover(text)),
        "normalize" => json!(p::normalize_title(title, v["expected"].as_i64())?),
        "extract" => json!(p::extract_title_body(
            v["index"].as_i64().unwrap_or(0),
            html,
            text
        )?),
        "publish" => p::prepare(&v["row"])?,
        "deduplicate" => json!(p::remove_duplicate(html)),
        "strip" => json!(p::strip_leading_title(text, title)),
        "generate" => {
            let boundaries = v["boundaries"]
                .as_array()
                .ok_or("missing boundaries")?
                .iter()
                .map(|b| Boundary {
                    line_idx: b["line_idx"].as_u64().unwrap_or(0) as usize,
                    title: s(b, "title").into(),
                    char_idx: 0,
                })
                .collect();
            json!(t::generate_epub(
                text,
                boundaries,
                v["renumber"].as_bool().unwrap_or(false),
                Path::new(s(v, "path")),
                title,
                s(v, "uuid")
            )?)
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
                Err(e) => json!({"ok":false,"error":e.to_string()}),
            }
        );
    }
}
