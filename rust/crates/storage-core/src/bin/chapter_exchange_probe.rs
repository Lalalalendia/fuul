use fuul_source_core::chapter_exchange as x;
use fuul_storage_core::{project_store::ProjectStore, Result};
use serde_json::{json, Value};
use std::{
    io::{self, BufRead},
    path::Path,
};
fn s<'a>(v: &'a Value, k: &str) -> &'a str {
    v[k].as_str().unwrap_or("")
}
fn dispatch(v: &Value) -> Result<Value> {
    let path = Path::new(s(v, "path"));
    let docx = v["docx"].as_bool().unwrap_or(false);
    let op = s(v, "op");
    match op {
        "inspect" => {
            if docx {
                x::inspect_docx(path)
            } else {
                x::inspect_zip(path)
            }
        }
        "parse" => x::parse_docx(path),
        "hash" => Ok(json!(x::source_hash(&v["source"]))),
        "name" => Ok(json!(x::suggested_name(
            s(v, "project"),
            s(v, "domain"),
            s(v, "kind"),
            docx
        ))),
        "matches" => Ok(json!(if docx {
            x::document_matches(&v["info"], &v["source"])
        } else {
            x::archive_matches(&v["info"], &v["source"])
        })),
        _ => {
            let mut store = ProjectStore::open_existing(Path::new(s(v, "db")))?;
            let id = v["source_id"].as_i64().unwrap_or(0);
            match op {
                "export" => store.export_chapters(id, path, s(v, "kind"), docx, s(v, "created")),
                "import" => store.import_chapters(
                    id,
                    path,
                    docx,
                    v["allow_other_source"].as_bool().unwrap_or(false),
                    s(v, "edited_at"),
                ),
                _ => Err("unknown operation".into()),
            }
        }
    }
}
fn main() {
    for line in io::stdin().lock().lines() {
        let result = line
            .map_err(|e| e.into())
            .and_then(|s| serde_json::from_str::<Value>(&s).map_err(|e| e.into()))
            .and_then(|v| dispatch(&v));
        println!(
            "{}",
            match result {
                Ok(data) => json!({"ok":true,"data":data}),
                Err(e) => json!({"ok":false,"error":e.to_string()}),
            }
        );
    }
}
