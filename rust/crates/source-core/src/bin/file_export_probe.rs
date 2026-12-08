use fuul_source_core::{
    book_text::{ConvertedDocument, Result},
    epub_export as epub, epub_import, file_identity as id, txt_structure as txt,
};
use serde_json::{json, Value};
use std::{
    fs,
    io::{self, BufRead},
    path::Path,
};
fn s<'a>(v: &'a Value, key: &str) -> &'a str {
    v[key].as_str().unwrap_or("")
}
fn arr<'a>(v: &'a Value, key: &str) -> Result<&'a Vec<Value>> {
    v[key]
        .as_array()
        .ok_or_else(|| format!("missing array {key}").into())
}
fn document(d: ConvertedDocument) -> Value {
    json!({"text":d.text,"source_format":d.source_format,"embedded_name":d.embedded_name})
}
fn dispatch(v: &Value) -> Result<Value> {
    let p = Path::new(s(v, "path"));
    let kind = s(v, "kind");
    let index = v["index"].as_i64().unwrap_or(0);
    let text = s(v, "text");
    let pattern = v["pattern"].as_str();
    Ok(match s(v, "op") {
        "identity" => id::source_identity(p, kind)?,
        "url" => json!(id::chapter_url(p, kind, index, s(v, "internal"))?),
        "remap" => json!(id::remap(p, kind, arr(v, "rows")?)?),
        "imported_identity" => id::imported_translation_identity(p, index)?,
        "prepare" => {
            let (target, d, materialized) = id::prepare_document(p, Path::new(s(v, "output")))?;
            json!({"name":target.file_name().unwrap_or_default().to_string_lossy(),"converted":document(d),"materialized":materialized,"written":if materialized{Some(fs::read_to_string(target)?)}else{None}})
        }
        "load_epub" => {
            let rows = epub_import::load_epub(p, None)?;
            json!(rows.iter().map(|r|->Result<Value>{Ok(json!({"chapter_index":r.chapter_index,"chapter_title":r.chapter_title,"chapter_url":id::chapter_url(p,"epub",0,&r.internal_path)?,"source_text":r.source_text,"parse_status":if r.source_text.is_empty(){"error"}else{"saved"},"parse_error":if r.source_text.is_empty(){"Пустой текст EPUB-главы"}else{""},"internal_path":r.internal_path}))}).collect::<Result<Vec<_>>>()?)
        }
        "scan" => json!(txt::scan(text, pattern)?
            .iter()
            .map(txt::as_json)
            .collect::<Vec<_>>()),
        "split" => json!(txt::split(text, pattern)?),
        "stats" => txt::stats(text, pattern)?,
        "edit" => {
            let mut editor = txt::Editor::new(text, txt::scan(text, pattern)?)?;
            let mut trace = Vec::new();
            for action in arr(v, "actions")? {
                let line = action["line"].as_u64().unwrap_or(0) as usize;
                match s(action, "op") {
                    "rename" => editor.rename(line, s(action, "title"))?,
                    "merge" => editor.merge_false_boundary(line)?,
                    "undo" => {
                        editor.undo_merge()?;
                    }
                    "add" => editor.add(line, s(action, "title"))?,
                    _ => return Err("unknown edit action".into()),
                }
                trace.push(json!({"boundaries":editor.boundaries().iter().map(txt::as_json).collect::<Vec<_>>(),"chapters":editor.assemble()}));
            }
            json!(trace)
        }
        "create_epub" => {
            let mut resources = if let Some(source) = v["source"].as_str() {
                epub::import_resources(Path::new(source))?.1
            } else {
                Vec::new()
            };
            for x in arr(v, "resources")? {
                let filename = s(x, "filename").to_owned();
                let resource = epub::Resource {
                    filename: filename.clone(),
                    content: fs::read(s(x, "path"))?,
                    media_type: s(x, "media_type").into(),
                };
                if let Some(i) = resources.iter().position(|r| r.filename == filename) {
                    resources[i] = resource;
                } else {
                    resources.push(resource);
                }
            }
            let chapters = arr(v, "chapters")?
                .iter()
                .map(|x| epub::Chapter {
                    filename: s(x, "filename").into(),
                    content: s(x, "content").into(),
                    title: s(x, "title").into(),
                })
                .collect();
            let cover = if let Some(path) = v["cover"].as_str() {
                let path = Path::new(path);
                Some(epub::Cover {
                    extension: format!(
                        ".{}",
                        path.extension().and_then(|s| s.to_str()).unwrap_or("")
                    ),
                    content: fs::read(path)?,
                    media_type: epub::media_type(&path.to_string_lossy()).into(),
                })
            } else {
                None
            };
            epub::create(
                p,
                &epub::Book {
                    title: s(v, "title").into(),
                    author: s(v, "author").into(),
                    language: s(v, "language").into(),
                    uuid: s(v, "uuid").into(),
                    chapters,
                    resources,
                    cover,
                },
            )?;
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
