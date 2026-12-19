//! Read-only projection of the exact database translation source contract.
use super::source_epub;
use fuul_storage_core::{
    project_store::{
        fixture_write::{ChapterIdentity, TranslationSource},
        ProjectGlossary,
    },
    Result,
};
use serde_json::{json, Value};
use std::path::Path;

pub fn review_chapter(root: &Path, key: ChapterIdentity) -> Result<Value> {
    let source = TranslationSource::review(root, key)?;
    let (_, _, xhtml_sha256) = source_epub::describe(&source);
    let glossary = ProjectGlossary::load(
        &root.join("projects.sqlite3"),
        [key.account, key.project, key.source, key.chapter],
    )?;
    Ok(json!({
        "chapter_index":key.chapter,"title":source.title(),
        "source_hash":source.source_hash(),"xhtml_sha256":xhtml_sha256,
        "glossary_sha256":glossary.revision(),"database_revision":source.revisions(),
        "source_chars":source.text().chars().count(),"glossary":glossary.summary()
    }))
}
