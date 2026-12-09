//! Rebuild the parent plan from the actual original and canonical durable
//! units. The same authority is used before requests and at publication.
use super::tree::{ready, PlanInput};
use crate::{
    book_text::Result,
    chapter_context::{field, list, sha},
    chapter_pipeline, publication_gate,
};
use serde_json::{json, Value};

pub struct Scope {
    source: String,
    chapter: String,
    document: String,
    prefix: String,
    ids: Vec<Value>,
    cap: usize,
}

impl Scope {
    pub fn new(
        original: &str,
        chapter: &str,
        document: &str,
        units: &[Value],
        prefix: &str,
        cap: usize,
    ) -> Result<Self> {
        let prepared = chapter_pipeline::prepare(original, chapter, "j0")?;
        let ids =
            chapter_pipeline::canonical_source_ids(list(&prepared["atoms"]), document, units)?;
        Ok(Self {
            source: field(&prepared, "cleaned_source"),
            chapter: chapter.to_owned(),
            document: document.to_owned(),
            prefix: prefix.to_owned(),
            ids,
            cap,
        })
    }

    pub fn from_checkpoint(
        original: &str,
        chapter: &str,
        document: &str,
        units: &[Value],
        checkpoint: &Value,
    ) -> Result<Self> {
        if checkpoint["source_hash"] != sha(original) {
            return Err("split original source hash mismatch".into());
        }
        let prefix = checkpoint["tree"]["log_prefix"]
            .as_str()
            .ok_or("missing split prefix")?;
        let cap = usize::try_from(
            checkpoint["_fuul_soft_target"]
                .as_u64()
                .ok_or("missing split cap")?,
        )?;
        Self::new(original, chapter, document, units, prefix, cap)
    }

    pub fn input(&self) -> PlanInput<'_> {
        PlanInput {
            source: &self.source,
            chapter: &self.chapter,
            document: &self.document,
            log_prefix: &self.prefix,
            ids: &self.ids,
            offset: 0,
            soft_target: self.cap,
        }
    }

    pub fn review(&self, original: &str, checkpoint: &Value) -> Result<Option<Value>> {
        let Some(mut result) = ready(self.input(), checkpoint)? else {
            return Ok(None);
        };
        let html = publication_gate::finalize(original, &field(&result, "html"), &self.chapter)?;
        result["html"] = json!(html);
        Ok(Some(result))
    }
}
