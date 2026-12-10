//! Register locally generated EPUB XHTML in the original project format.
//! Offline project owner only; the Python manager does not use this lock.
use crate::{
    quality_store::{QualityStore, Revision, SourceSnapshot},
    settings_io, Result,
};
use fuul_source_core::{chapter_pipeline, epub_import, publication_gate};
use serde_json::{json, Value};
use std::path::Path;

pub mod audit;
mod paths;
pub mod repair;
mod split;

/// One locally owned project output target for an entire paid EPUB batch.
/// IDs are supplied by the manager in the original chapter order.
pub struct BatchPublication<'a> {
    pub project: &'a Path,
    pub output_directory: &'a Path,
    pub suffix: &'a str,
    pub provider: Option<&'a str>,
    pub overwrite: bool,
    pub now: f64,
    pub completed_ids: &'a [String],
}

pub struct ProjectChapter<'a> {
    pub project: &'a Path,
    /// Relative to the project folder, e.g. "translated".
    pub output_directory: &'a Path,
    pub epub: &'a str,
    pub chapter: &'a str,
    pub suffix: &'a str,
    pub provider: Option<&'a str>,
    pub source: &'a str,
    pub review: &'a Value,
    pub overwrite: bool,
    pub now: f64,
}

fn validate_review<'a>(input: &ProjectChapter<'a>) -> Result<&'a str> {
    if input.review["status"] != "READY_FOR_REVIEW"
        || input.review["chapter_path"] != input.chapter
        || input.review["epub_path"] != input.epub
    {
        return Err("invalid review scope".into());
    }
    let html = input.review["html"]
        .as_str()
        .ok_or("missing reviewed XHTML")?;
    let (valid, _) = publication_gate::validate(input.source, html, input.chapter);
    if !valid {
        return Err("publication gate rejected reviewed XHTML".into());
    }
    // Read the original again at commit; never register a new source under
    // a review produced from an older source document.
    if epub_import::read_original_chapter(Path::new(input.epub), input.chapter)? != input.source {
        return Err("original EPUB changed before publication".into());
    }
    Ok(html)
}

pub(crate) fn persist(
    input: ProjectChapter<'_>,
    split_checkpoint: Option<&Value>,
) -> Result<Value> {
    let source = input.source;
    let chapter = input.chapter;
    let review = input.review;
    persist_with(input, |snapshot| {
        if let Some(checkpoint) = split_checkpoint {
            split::verified(source, chapter, review, checkpoint, snapshot)
        } else {
            chapter_pipeline::bind_durable_provenance(
                review,
                &snapshot.document_id,
                &snapshot.units,
            )
        }
    })
}

/// The original emergency assembler stores a revision without a
/// source-unit graph. Only the complete-set queue boundary calls this.
pub(crate) fn persist_emergency(input: ProjectChapter<'_>) -> Result<Value> {
    persist_with(input, |_| Ok(Vec::new()))
}

pub(crate) fn persist_with(
    input: ProjectChapter<'_>,
    provenance: impl FnOnce(&SourceSnapshot) -> Result<Vec<Value>>,
) -> Result<Value> {
    let html = validate_review(&input)?;
    let target = paths::Target::new(
        input.project,
        input.output_directory,
        input.epub,
        input.chapter,
        input.suffix,
    )?;
    let _lock = settings_io::lock(&target.map)?;
    let mut map = paths::read_map(&target.map)?;
    paths::check_output(&target.output, html, input.overwrite)?;
    let mut store = QualityStore::open(&target.root)?;
    let snapshot = store.register_source(input.chapter, input.source, input.now)?;
    let provenance = provenance(&snapshot)?;
    store.validate_provenance(&snapshot.document_id, &provenance)?;
    // The original Python writes the file before the DB. Register the
    // immutable revision first so no new mapped output lacks provenance.
    // Retry is idempotent if a subsequent file/map step fails.
    let revision = store.record_revision(Revision {
        original_path: input.chapter,
        source: input.source,
        translated: html,
        suffix: input.suffix,
        provider: input.provider,
        document: Some(&snapshot.document_id),
        provenance: &provenance,
        quality_status: "deterministic_accepted",
        now: input.now,
    })?;
    if !paths::same_output(&target.output, html)? {
        settings_io::write_bytes(&target.output, html.as_bytes())?;
    }
    paths::register(&mut map, input.chapter, input.suffix, &target.relative)?;
    settings_io::write(&target.map, &map)?;
    Ok(json!({
        "status":"COMPLETED","revision_id":revision,"document_id":snapshot.document_id,
        "relative_path":target.relative,"quality_status":store.revision(revision)?
            .ok_or("missing saved revision")?["quality_status"]
    }))
}
