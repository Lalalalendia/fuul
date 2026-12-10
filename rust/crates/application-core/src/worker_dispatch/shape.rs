//! One manager-supplied step for an exclusively owned project task.
use crate::chapter_primary::PrimaryChapter;
use fuul_source_core::epub_batch::BatchGlossary;

pub struct WorkerStep<'a> {
    /// Local project, exact worker generation, prompt and provider settings.
    /// For non-single tasks the chapter-local number/document are unused.
    pub primary: PrimaryChapter<'a>,
    /// Original project EPUB; must match the owned task payload.
    pub epub: &'a str,
    /// Effective project glossary and chapter context.
    pub context: &'a BatchGlossary<'a>,
    /// Fresh batch child IDs in the exact current payload chapter order.
    /// Recompute when a partially successful batch leaves a smaller task.
    pub completed_ids: &'a [String],
    /// Explicit new proactive split plan (target units, log prefix).
    /// A persisted split checkpoint always takes precedence.
    pub split: Option<(usize, &'a str)>,
}
