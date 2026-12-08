use fuul_source_core::{
    book_text::{self, Result},
    epub_import, ready_translation,
};
use serde_json::{json, Value};
use std::{
    fs,
    io::{self, BufRead},
    path::{Path, PathBuf},
};
fn s<'a>(v: &'a Value, k: &str) -> &'a str {
    v[k].as_str().unwrap_or("")
}
fn b(v: &Value, k: &str) -> bool {
    v[k].as_bool().unwrap_or(false)
}
fn dispatch(v: &Value) -> Result<Value> {
    let p = Path::new(s(v, "path"));
    Ok(match s(v,"op"){
        "normalize"=>{let (text,changed)=book_text::normalize_n21_full_translation_text(s(v,"text"));json!([text,changed])},
        "docx"=>json!(book_text::docx_bytes_to_text_fast(&fs::read(p)?,b(v,"keep_empty"),b(v,"textboxes"))?),
        "convert"=>{let d=book_text::convert_document(p)?;json!({"text":d.text,"source_format":d.source_format,"embedded_name":d.embedded_name})},
        "zip_docx"=>{let (text,name)=book_text::zip_docx_to_text(p,v["selected"].as_str(),b(v,"textboxes"))?;json!([text,name])},
        "text_to_html"=>json!(ready_translation::text_to_html(s(v,"text"))),
        "candidate"=>ready_translation::make_candidate(s(v,"title"),s(v,"body"),v["ordinal"].as_i64().unwrap_or(1),s(v,"origin"))?,
        "documents"=>{let paths=v["paths"].as_array().ok_or("missing paths")?.iter().map(|x|PathBuf::from(x.as_str().unwrap_or(""))).collect::<Vec<_>>();json!(ready_translation::load_documents(&paths)?)},
        "prepare"=>json!(ready_translation::import_as_html(v["items"].as_array().ok_or("missing items")?)?),
        "inspect_epub"=>json!(epub_import::inspect_epub(p)?.iter().map(|c|json!({"internal_path":c.internal_path,"title":c.title,"estimated_chars":c.estimated_chars})).collect::<Vec<_>>()),
        "load_epub"=>{
            let selected=v["selected"].as_array().map(|a|a.iter().filter_map(Value::as_str).map(str::to_owned).collect::<Vec<_>>());
            json!(epub_import::load_epub(p,selected.as_deref())?.iter().map(|c|json!({"internal_path":c.internal_path,"chapter_index":c.chapter_index,"chapter_title":c.chapter_title,"source_text":c.source_text,"parse_status":if c.source_text.is_empty(){"error"}else{"saved"},"parse_error":if c.source_text.is_empty(){"Пустой текст EPUB-главы"}else{""}})).collect::<Vec<_>>())
        },
        "ready_epub"=>json!(ready_translation::load_ready_epub(p)?),
        _=>return Err("unknown operation".into())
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
