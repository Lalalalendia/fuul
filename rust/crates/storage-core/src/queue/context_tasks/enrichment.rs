//! Chapter-scoped prompt and conflict projection.
use super::{
    cache,
    capture::{chapter, ContextBatch},
};
use crate::Result;
use fuul_source_core::{
    chapter_context as c, chapter_context_wire as wire, epub_batch::BatchGlossary,
    translation_context,
};
use serde_json::Value;

impl ContextBatch<'_> {
    pub fn prompt(&self, pending: &[Value]) -> Result<String> {
        let mut selected = Vec::new();
        for doc in pending {
            let path = chapter(doc)?;
            let raw = self
                .source
                .chapters
                .iter()
                .find(|(p, _)| p.replace('\\', "/") == path)
                .ok_or("unknown context prompt chapter")?;
            selected.push((path.to_owned(), raw.1.clone()));
        }
        let glossary = BatchGlossary {
            glossary: self.rules.glossary,
            versions: self.rules.versions,
            folder: self.rules.project.to_str().ok_or("invalid project path")?,
            authority: self.rules.authority,
            snapshots: &Value::Null,
            enabled: false,
            advisory_limit: self.rules.advisory_limit,
        };
        let prompt = glossary.prompt(&selected)?;
        let anchor = wire::predecessor_anchor(&self.documents, pending, &self.anchor);
        wire::build_prompt(pending, &prompt, &anchor)
    }

    pub(super) fn refresh_conflicts(&self, snapshot: &Value, now: f64) -> Result<usize> {
        let path = chapter(snapshot)?;
        let glossary = translation_context::apply_versioning(
            self.rules.glossary,
            self.rules.versions,
            &[path.to_owned()],
            self.rules.project.to_str().ok_or("invalid project path")?,
        )?;
        let rows = c::conflicts(snapshot, &glossary, path);
        cache::conflicts(self.rules.project, path, snapshot, &rows, now)?;
        Ok(rows.len())
    }
}
