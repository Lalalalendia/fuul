//! Finalize an owned single EPUB chapter locally; publication and quality
//! revision registration remain separate original project-manager effects.
use crate::types::{Error, Result};
use fuul_source_core::{chapter_pipeline, epub_import};
use fuul_storage_core::queue::{Finalization, Queue};
use serde_json::{json, Value};
use std::path::Path;

#[derive(Clone, Copy)]
pub struct LocalChapter<'a> {
    pub parent: &'a str,
    pub worker: &'a str,
    /// Independently retained source fingerprint from preparation.
    pub source_hash: &'a str,
    pub chapter_no: i64,
    pub document: &'a str,
    pub glossary: &'a [Value],
    /// Private scratch directory, not the EPUB output or published map.
    pub review_directory: &'a Path,
}

pub fn finalize_deferred_chapter(queue: &Queue, input: LocalChapter<'_>) -> Result<Value> {
    let Some(view) = queue
        .finalization_view(input.parent, input.worker)
        .map_err(|_| Error::Storage)?
    else {
        return Ok(json!({"status":"STALE_OWNER"}));
    };
    let payload = view.payload();
    if payload[0] != "epub" {
        return Err(Error::InvalidConfiguration);
    }
    let epub = payload[1].as_str().ok_or(Error::InvalidConfiguration)?;
    let chapter = payload[2].as_str().ok_or(Error::InvalidConfiguration)?;
    let source =
        epub_import::read_original_chapter(Path::new(epub), chapter).map_err(|_| Error::Storage)?;
    let mut result = build_review(input, &view, &source)?;
    if result["status"] != "READY_FOR_REVIEW" {
        return Ok(result);
    }
    let Some(path) = queue
        .stage_review(&view, input.review_directory, &result)
        .map_err(|_| Error::Storage)?
    else {
        return Ok(json!({"status":"STALE_OWNER"}));
    };
    result["review_path"] = json!(path.to_str().ok_or(Error::Storage)?);
    Ok(result)
}

pub(crate) fn build_review(
    input: LocalChapter<'_>,
    view: &Finalization,
    source: &str,
) -> Result<Value> {
    let checkpoint = &view.payload()[3]["recovery_checkpoint"];
    let job = checkpoint["coverage"]["job_id"]
        .as_str()
        .filter(|value| !value.is_empty())
        .ok_or(Error::InvalidConfiguration)?;
    let chapter = view.payload()[2]
        .as_str()
        .ok_or(Error::InvalidConfiguration)?;
    if checkpoint["mode"] != "coverage_v2"
        || checkpoint["deferred_recovery"] != true
        || checkpoint["finalize_only"] != true
        || (view.debts().is_empty() && checkpoint["_fuul_primary_complete"] != true)
    {
        return Err(Error::InvalidConfiguration);
    }
    let repairs = match collect(view, job, chapter)? {
        Recovery::Wait => return Ok(json!({"status":"WAITING_FOR_DEBT"})),
        Recovery::Failed => return Ok(json!({"status":"RECOVERY_EXHAUSTED"})),
        Recovery::Ready(repairs) => repairs,
    };
    let mut result = chapter_pipeline::resume_deferred(
        source,
        chapter,
        input.source_hash,
        checkpoint,
        &repairs,
        input.chapter_no,
        input.document,
        input.glossary,
    )
    .map_err(|_| Error::InvalidConfiguration)?;
    if result["status"] != "READY_FOR_REVIEW" {
        return Ok(result);
    }
    result["task_id"] = json!(view.parent());
    result["source_hash"] = json!(input.source_hash);
    result["epub_path"] = view.payload()[1].clone();
    result["chapter_path"] = json!(chapter);
    result["document_id"] = json!(input.document);
    Ok(result)
}

enum Recovery {
    Wait,
    Failed,
    Ready(Vec<Value>),
}

fn collect(view: &Finalization, job: &str, chapter: &str) -> Result<Recovery> {
    let mut completed = Vec::new();
    let checkpoint = &view.payload()[3]["recovery_checkpoint"];
    let applied = checkpoint["_fuul_applied_debts"]
        .as_array()
        .map(Vec::as_slice)
        .unwrap_or(&[]);
    if applied.iter().any(|id| {
        !view
            .debts()
            .iter()
            .any(|debt| debt["debt_id"] == *id && debt["status"] == "completed")
    }) {
        return Err(Error::InvalidConfiguration);
    }
    let mut failed = false;
    let mut active = false;
    for debt in view.debts() {
        if debt["job_id"] != job || debt["chapter_path"] != chapter {
            return Err(Error::InvalidConfiguration);
        }
        match debt["status"].as_str() {
            Some("failed") => failed = true,
            Some("pending" | "in_progress") => active = true,
            Some("completed") => {
                if !applied.contains(&debt["debt_id"]) {
                    completed.push(debt["result"].clone());
                }
            }
            _ => return Err(Error::InvalidConfiguration),
        }
    }
    if active {
        Ok(Recovery::Wait)
    } else if failed {
        Ok(Recovery::Failed)
    } else {
        Ok(Recovery::Ready(completed))
    }
}

#[cfg(test)]
mod tests;
