//! Bind each raw emergency task to the original chapter before any paid
//! request and again before committing coverage or results.
use crate::Result;
use fuul_source_core::{chapter_context::sha, emergency_chunk, epub_import};
use serde_json::Value;
use std::path::Path;

pub fn emergency_source(payload: &Value) -> Result<String> {
    if payload[0] != "epub_chunk" || payload.as_array().is_none_or(|v| v.len() < 8) {
        return Err("invalid emergency task payload".into());
    }
    let epub = payload[1].as_str().ok_or("missing EPUB path")?;
    let chapter = payload[2].as_str().ok_or("missing chapter path")?;
    let original = epub_import::read_original_chapter(Path::new(epub), chapter)?;
    let parts = emergency_chunk::plan(&original)?;
    let index = usize::try_from(payload[4].as_u64().ok_or("invalid chunk index")?)?;
    let chunk = parts
        .chunks
        .get(index)
        .ok_or("chunk index outside original")?;
    if payload[3] != *chunk
        || payload[5].as_u64() != Some(parts.chunks.len() as u64)
        || payload[6] != parts.prefix
        || payload[7] != parts.suffix
    {
        return Err("emergency task does not match exact original split".into());
    }
    let link = &payload[8]["_fuul_emergency"];
    if !link.is_null()
        && (link["source_hash"] != sha(&original)
            || link["parent"].as_str().is_none_or(str::is_empty))
    {
        return Err("emergency generation mismatch".into());
    }
    Ok(emergency_chunk::wrap(chunk))
}
