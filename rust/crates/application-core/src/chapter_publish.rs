//! Local single-EPUB completion using the original project output format.
use crate::{
    chapter_finalize::{build_review, LocalChapter},
    chapter_residual,
    types::{Error, Result},
};
use fuul_source_core::epub_import;
use fuul_storage_core::{epub_project::ProjectChapter, queue::Queue};
use serde_json::{json, Value};
use std::path::Path;

pub struct PublishChapter<'a> {
    pub local: LocalChapter<'a>,
    pub project: &'a Path,
    pub output_directory: &'a Path,
    pub suffix: &'a str,
    pub provider: Option<&'a str>,
    pub overwrite: bool,
    pub now: f64,
}

/// Rebuild from the owned checkpoint, not from caller-editable review JSON.
/// Success means local registration, not a remote Rulate publication.
pub fn publish_deferred_chapter(queue: &Queue, input: PublishChapter<'_>) -> Result<Value> {
    let Some(view) = queue
        .finalization_view(input.local.parent, input.local.worker)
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
    let review = build_review(input.local, &view, &source)?;
    if review["status"] == "NEEDS_REPAIR" {
        return chapter_residual::replan(queue, &view, &review, input.now);
    }
    if review["status"] != "READY_FOR_REVIEW" {
        return Ok(review);
    }
    queue
        .publish_finalization(
            &view,
            ProjectChapter {
                project: input.project,
                output_directory: input.output_directory,
                epub,
                chapter,
                suffix: input.suffix,
                provider: input.provider,
                source: &source,
                review: &review,
                overwrite: input.overwrite,
                now: input.now,
            },
        )
        .map(|value| value.unwrap_or_else(|| json!({"status":"STALE_OWNER"})))
        .map_err(|_| Error::Storage)
}
