//! Verify every selected chapter against exact current EPUB and caller-owned predecessor evidence.
use super::super::context_tasks::{load_chapter_context, ContextRules};
use crate::Result;
use fuul_source_core::{chapter_context as c, epub_import, source_snapshot};
use serde_json::Value;

pub(super) fn load(
    rules: ContextRules<'_>,
    chapters: &[String],
    predecessors: &Value,
) -> Result<Vec<Value>> {
    let hash = c::glossary_fingerprint(rules.glossary);
    let mut rows = Vec::new();
    for chapter in chapters {
        let dependency = predecessors
            .get(chapter)
            .ok_or("missing current predecessor evidence")?;
        let source = epub_import::read_original_chapter(rules.epub, chapter)?;
        let prepared = source_snapshot::prepare_source(&source, "", chapter, None);
        let source_hash = prepared["source_hash"]
            .as_str()
            .ok_or("missing prepared source hash")?;
        let snapshot =
            load_chapter_context(rules.project, chapter)?.ok_or("missing chapter context")?;
        if !c::current(&snapshot, source_hash, &hash, dependency) {
            return Err(format!("stale chapter context: {chapter}").into());
        }
        rows.push(snapshot);
    }
    Ok(rows)
}
