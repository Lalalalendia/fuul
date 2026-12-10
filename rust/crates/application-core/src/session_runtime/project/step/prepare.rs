//! Resolve immutable task source and scoped bindings before dispatch.
use super::super::ProjectDriver;
use crate::types::{Error, Result};
use fuul_source_core::{chapter_context::sha, chapter_pipeline, emergency_chunk, epub_import};
use fuul_storage_core::queue::{emergency_source, Finalization};
use serde_json::{json, Value};
use std::path::Path;

fn child_id(kind: &str, parent: &str, child: &Value) -> String {
    format!("fuul-{kind}:{}", sha(&json!([parent, child]).to_string()))
}

pub(super) struct Prepared {
    pub(super) number: i64,
    pub(super) source: String,
    pub(super) prompt: String,
    pub(super) glossary: Vec<Value>,
    pub(super) children: Vec<String>,
    pub(super) emergency: Vec<String>,
    pub(super) split: Option<usize>,
}

impl ProjectDriver {
    pub(super) fn prepare(&self, owned: &Finalization) -> Result<Prepared> {
        let payload = owned.payload();
        let mut out = Prepared {
            number: 0,
            source: String::new(),
            prompt: String::new(),
            glossary: Vec::new(),
            children: Vec::new(),
            emergency: Vec::new(),
            split: None,
        };
        match payload[0].as_str() {
            Some("epub" | "epub_chunk") => self.prepare_chapter(owned, &mut out)?,
            Some("epub_batch") => {
                let paths = payload[2].as_array().ok_or(Error::InvalidConfiguration)?;
                out.children = paths
                    .iter()
                    .map(|path| child_id("batch", owned.parent(), path))
                    .collect();
            }
            _ => {}
        }
        Ok(out)
    }

    fn prepare_chapter(&self, owned: &Finalization, out: &mut Prepared) -> Result<()> {
        let payload = owned.payload();
        if payload[1].as_str() != Some(&self.epub) {
            return Err(Error::InvalidConfiguration);
        }
        let chapter = payload[2].as_str().ok_or(Error::InvalidConfiguration)?;
        out.number = *self
            .numbers
            .get(chapter)
            .ok_or(Error::InvalidConfiguration)?;
        out.source = if payload[0] == "epub_chunk" {
            emergency_source(payload).map_err(|_| Error::InvalidConfiguration)?
        } else {
            epub_import::read_original_chapter(Path::new(&self.epub), chapter)
                .map_err(|_| Error::Storage)?
        };
        out.prompt = self
            .bindings()?
            .chapter_prompt(chapter, &out.source)
            .map_err(|_| Error::InvalidConfiguration)?;
        out.glossary = self.glossary_rows(chapter)?;
        if payload[0] == "epub" {
            self.split_plan(owned, out)?;
        }
        Ok(())
    }

    fn split_plan(&self, owned: &Finalization, out: &mut Prepared) -> Result<()> {
        if let Some(target) = self.settings.split_soft_target {
            if owned.payload()[3]["recovery_checkpoint"].is_null() {
                let chapter = owned.payload()[2]
                    .as_str()
                    .ok_or(Error::InvalidConfiguration)?;
                let prepared = chapter_pipeline::prepare(&out.source, chapter, "j0")
                    .map_err(|_| Error::InvalidConfiguration)?;
                let atoms = prepared["atoms"]
                    .as_array()
                    .ok_or(Error::InvalidConfiguration)?;
                out.split = (atoms.len() > target).then_some(target);
            }
        }
        if self.settings.chunk_on_error {
            if let Ok(parts) = emergency_chunk::plan(&out.source) {
                out.emergency = parts
                    .chunks
                    .iter()
                    .enumerate()
                    .map(|(index, _)| child_id("chunk", owned.parent(), &json!(index)))
                    .collect();
            }
        }
        Ok(())
    }
}
