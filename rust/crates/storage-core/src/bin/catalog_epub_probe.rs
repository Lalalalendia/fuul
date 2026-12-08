use fuul_source_core::epub_update;
use fuul_storage_core::{project_store::catalog_ops as c, Result};
use serde_json::{json, Value};
use std::{
    io::{self, BufRead},
    path::{Path, PathBuf},
};
fn s<'a>(v: &'a Value, k: &str) -> &'a str {
    v[k].as_str().unwrap_or("")
}
fn dispatch(v: &Value) -> Result<Value> {
    let root = Path::new(s(v, "root"));
    let path = Path::new(s(v, "path"));
    let external = v["external"].as_str().map(Path::new);
    Ok(match s(v, "op") {
        "portfolio" => c::portfolio(root, external)?,
        "details" => c::details(
            root,
            v["id"].as_i64().unwrap_or(0),
            s(v, "catalog"),
            external,
            v["max_toc"].as_i64().unwrap_or(300),
        )?
        .unwrap_or(Value::Null),
        "export" => {
            let keys = v["keys"].as_array().map(|a| {
                a.iter()
                    .filter_map(Value::as_str)
                    .map(str::to_owned)
                    .collect::<Vec<_>>()
            });
            json!(c::export(
                root,
                path,
                external,
                keys.as_deref(),
                s(v, "created")
            )?)
        }
        "rulate_id" => json!(c::rulate_id(s(v, "url"))),
        "update" => {
            let replacements = v["replacements"]
                .as_array()
                .ok_or("missing replacement list")?
                .iter()
                .map(|r| epub_update::Replacement {
                    internal_path: s(r, "internal_path").into(),
                    file: PathBuf::from(s(r, "file")),
                })
                .collect::<Vec<_>>();
            epub_update::update(path, Path::new(s(v, "output")), &replacements)?;
            json!(true)
        }
        _ => return Err("unknown operation".into()),
    })
}
fn main() {
    for line in io::stdin().lock().lines() {
        let result = line
            .map_err(|e| e.into())
            .and_then(|line| serde_json::from_str::<Value>(&line).map_err(|e| e.into()))
            .and_then(|v| dispatch(&v));
        println!(
            "{}",
            match result {
                Ok(data) => json!({"ok":true,"data":data}),
                Err(err) => json!({"ok":false,"error":err.to_string()}),
            }
        );
    }
}
