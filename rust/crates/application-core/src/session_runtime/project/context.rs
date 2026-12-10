//! Current version-scoped prompt and QC rows, never concatenate global
//! conflicting bindings for a single chapter or recovery pack.
use super::ProjectDriver;
use crate::types::{Error, Result};
use fuul_source_core::{epub_batch::BatchGlossary, translation_context};
use serde_json::{json, Value};

impl ProjectDriver {
    pub(super) fn bindings(&self) -> Result<BatchGlossary<'_>> {
        let s = &self.settings;
        Ok(BatchGlossary {
            glossary: &s.glossary,
            versions: &s.versions,
            folder: self.project.to_str().ok_or(Error::InvalidConfiguration)?,
            authority: &s.authority,
            snapshots: &s.snapshots,
            enabled: s.context_enabled,
            advisory_limit: s.advisory_limit,
        })
    }

    pub(super) fn glossary_rows(&self, chapter: &str) -> Result<Vec<Value>> {
        let context = self.bindings()?;
        let rows = translation_context::apply_versioning(
            context.glossary,
            context.versions,
            &[chapter.to_owned()],
            context.folder,
        )
        .map_err(|_| Error::InvalidConfiguration)?;
        Ok(rows
            .into_iter()
            .map(|(key, mut value)| {
                if !value.is_object() {
                    value = json!({"rus":value});
                }
                value["original"] = json!(key);
                value
            })
            .collect())
    }

    pub(super) fn debt_context(&self, pack: &Value) -> Result<(String, String)> {
        let items = pack["items"]
            .as_array()
            .ok_or(Error::InvalidConfiguration)?;
        let mut chapters = Vec::new();
        let mut nodes = Vec::new();
        for item in items {
            let path = item["chapter_id"]
                .as_str()
                .ok_or(Error::InvalidConfiguration)?;
            if !self.numbers.contains_key(path) {
                return Err(Error::InvalidConfiguration);
            }
            if !chapters.iter().any(|chapter| chapter == path) {
                chapters.push(path.to_owned());
            }
            let texts = item["payload"]["source_texts"]
                .as_array()
                .ok_or(Error::InvalidConfiguration)?;
            for text in texts {
                nodes.push(text.as_str().ok_or(Error::InvalidConfiguration)?.to_owned());
            }
        }
        let context = self.bindings()?;
        let compiled = translation_context::compile(
            &translation_context::Scope {
                glossary: context.glossary,
                versions: context.versions,
                folder: context.folder,
                authority: context.authority,
                snapshots: context.snapshots,
                chapter_context_enabled: context.enabled,
                chapters: &chapters,
                nodes: &nodes,
                advisory_limit: context.advisory_limit,
            },
            None,
        )
        .map_err(|_| Error::InvalidConfiguration)?;
        let prompt =
            translation_context::format(&compiled).map_err(|_| Error::InvalidConfiguration)?;
        Ok((prompt, self.settings.custom_prompt.clone()))
    }
}
