//! Capture exact chapter source used for one discovery request.
use super::super::identity::BatchSource;
use crate::Result;
use fuul_source_core::glossary_batch::visible_source;
use serde_json::{json, Value};

#[derive(Debug, PartialEq, Eq)]
pub struct DiscoverySource {
    source: BatchSource,
    documents: Vec<Value>,
}

impl DiscoverySource {
    pub fn load(payload: &Value) -> Result<Self> {
        if payload[0] != "glossary_batch_task" || payload[3]["phase"] != "discovery" {
            return Err("not a two-phase glossary discovery task".into());
        }
        let source = BatchSource::load(&json!(["epub_batch", payload[1], payload[2]]))?;
        let documents = source
            .chapters
            .iter()
            .map(|(chapter, html)| json!({"chapter":chapter,"text":visible_source(html)}))
            .collect();
        Ok(Self { source, documents })
    }

    pub fn documents(&self) -> &[Value] {
        &self.documents
    }

    pub fn hashes(&self) -> Value {
        self.source.hashes()
    }

    pub(super) fn check(&self, payload: &Value) -> Result<()> {
        if self != &Self::load(payload)? {
            return Err("glossary discovery source changed after request".into());
        }
        Ok(())
    }
}
