use fuul_source_core::{
    book_text::Result, chapter_split, emergency_chunk, request_budget as b, source_snapshot as s,
    translation_atoms as a, translation_prompt,
};
use serde_json::{json, Value};
use std::io::{self, BufRead};
fn strv<'a>(v: &'a Value, k: &str) -> &'a str {
    v[k].as_str().unwrap_or("")
}
fn arr<'a>(v: &'a Value, k: &str) -> &'a [Value] {
    v[k].as_array().map(Vec::as_slice).unwrap_or(&[])
}
fn n(v: &Value, k: &str, d: i64) -> i64 {
    v[k].as_i64().unwrap_or(d)
}
fn run(v: &Value) -> Result<Value> {
    let text = strv(v, "text");
    let html = strv(v, "html");
    let path = strv(v, "path");
    let title = strv(v, "title");
    let next = strv(v, "next");
    let atoms = arr(v, "atoms");
    Ok(match strv(v, "op") {
        "split" => {
            let cap = n(v, "cap", 480);
            if cap <= 0 {
                return Err("nonpositive cap".into());
            }
            json!(s::split(text, cap as usize)?)
        }
        "dom_split_units" | "dom_split_ratio" => {
            let result = if strv(v, "op") == "dom_split_units" {
                chapter_split::by_units(html, n(v, "target", 1).max(1) as usize)?
            } else {
                chapter_split::by_ratio(html, v["ratio"].as_f64().unwrap_or(0.5))?
            };
            json!(result.map(|s| (s.left, s.right, s.merge_path)))
        }
        "dom_merge" => {
            let path: Vec<usize> = serde_json::from_value(v["merge_path"].clone())?;
            json!(chapter_split::merge(
                strv(v, "left"),
                strv(v, "right"),
                &path
            )?)
        }
        "emergency_split" => {
            let parts = emergency_chunk::split(html);
            json!([parts.prefix, parts.chunks, parts.suffix])
        }
        "emergency_body" => json!(emergency_chunk::body_content(html)),
        "classify" => s::classify_text(text),
        "hint" => json!(s::tail_hint(text)),
        "next" => json!(s::next_tail(text, v["current"].as_i64(), next)),
        "nodes" => json!(s::classify_nodes(html, path, title, next)),
        "strip" => json!(s::strip_noise(html, path, title, next)),
        "snapshot" => s::snapshot(strv(v, "document"), html, path, next),
        "prepare_source" => s::prepare_source(
            html,
            strv(v, "document"),
            path,
            v["durable"].as_array().map(Vec::as_slice),
        ),
        "prepare_target" => s::prepare_target(html),
        "provider" => json!(s::provider_bundle(html)),
        "atoms" => json!(a::atoms(
            arr(v, "units"),
            strv(v, "job"),
            strv(v, "chapter"),
            v["ids"].as_array().map(Vec::as_slice)
        )?),
        "domains" => json!(a::domain_rows(atoms)),
        "groups" => json!(a::groups(
            atoms,
            n(v, "max_atoms", 8),
            n(v, "max_chars", 1400)
        )),
        "serialize" => json!(a::serialize(
            atoms,
            arr(v, "groups"),
            v["include_job"].as_bool().unwrap_or(false)
        )?),
        "coverage_prompt" => json!(translation_prompt::coverage_prompt(
            atoms,
            strv(v, "job"),
            strv(v, "custom"),
            strv(v, "glossary")
        )?),
        "meaningful" => json!([
            a::meaningful_target(strv(v, "target")),
            a::meaningful_unit(text, strv(v, "target"))
        ]),
        "fair" => json!(b::fair(
            n(v, "hard", 1),
            n(v, "instances", 1),
            n(v, "active", 0)
        )),
        "scope_hash" => json!(b::scope_hash(
            strv(v, "parent"),
            strv(v, "job"),
            strv(v, "chapter"),
            &v["payload"]
        )),
        "debt" => b::debt_item(&v["row"], v["now"].as_f64().unwrap_or(0.0))?,
        "pack" => json!(b::pack_items(
            arr(v, "items"),
            &v["budget"],
            strv(v, "prefix")
        )?),
        "split_pack" => json!(b::split_pack(&v["pack"], strv(v, "left"), strv(v, "right"))),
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
