//! Immutable source, project and glossary scope for one context batch.
use super::{
    super::{finalization::Finalization, identity::BatchSource},
    cache,
};
use crate::Result;
use fuul_source_core::{
    chapter_context as c, chapter_context_wire as wire, epub_batch::BatchGlossary,
    glossary_discovery::OrderedObject, translation_context,
};
use serde_json::{json, Value};
use std::path::Path;

#[derive(Clone, Copy)]
pub struct ContextRules<'a> {
    pub project: &'a Path,
    pub epub: &'a Path,
    pub glossary: &'a OrderedObject,
    pub versions: &'a OrderedObject,
    pub authority: &'a Value,
    pub advisory_limit: i64,
}

impl ContextRules<'_> {
    pub fn scope(&self) -> Result<String> {
        Ok(c::sha(
            &json!([
                self.project.canonicalize()?,
                self.epub.canonicalize()?,
                self.glossary,
                self.versions,
                self.authority,
                self.advisory_limit
            ])
            .to_string(),
        ))
    }
}

pub struct ContextBatch<'a> {
    rules: ContextRules<'a>,
    source: BatchSource,
    documents: Vec<Value>,
    glossary_hash: String,
    scope: String,
    anchor: Value,
}

fn source(payload: &Value, rules: ContextRules<'_>) -> Result<BatchSource> {
    if payload[0] != "chapter_context_task" || payload[1].as_str() != rules.epub.to_str() {
        return Err("invalid context task source scope".into());
    }
    if !payload[3].is_null() && !payload[3].is_object() {
        return Err("invalid context task metadata".into());
    }
    let mut batch = payload.clone();
    batch[0] = json!("epub_batch");
    BatchSource::load(&batch)
}

fn chapter(doc: &Value) -> Result<&str> {
    doc["chapter_path"]
        .as_str()
        .ok_or_else(|| "missing context chapter".into())
}

impl<'a> ContextBatch<'a> {
    pub fn capture(owned: &Finalization, rules: ContextRules<'a>) -> Result<Self> {
        if !owned.debts().is_empty() {
            return Err("context task has translation debts".into());
        }
        let source = source(owned.payload(), rules)?;
        let metadata = &owned.payload()[3];
        let documents = wire::documents(&source.chapters, &metadata["predecessors"])?;
        let glossary_hash = c::glossary_fingerprint(rules.glossary);
        let scope = c::sha(
            &json!([rules.scope()?, documents, metadata["predecessor_anchor"]]).to_string(),
        );
        Ok(Self {
            rules,
            source,
            documents,
            glossary_hash,
            scope,
            anchor: metadata["predecessor_anchor"].clone(),
        })
    }

    pub fn scope(&self) -> &str {
        &self.scope
    }

    pub fn documents(&self) -> &[Value] {
        &self.documents
    }

    pub(super) fn recheck(&self, owned: &Finalization) -> Result<()> {
        let fresh = Self::capture(owned, self.rules)?;
        if fresh.source != self.source || fresh.scope != self.scope {
            return Err("context source changed since request".into());
        }
        Ok(())
    }

    pub(super) fn current(&self, doc: &Value) -> Result<Option<Value>> {
        let path = chapter(doc)?;
        let hash = doc["source_hash"].as_str().ok_or("missing source hash")?;
        Ok(cache::load_chapter_context(self.rules.project, path)?
            .filter(|s| c::current(s, hash, &self.glossary_hash, &doc["predecessor"])))
    }

    pub fn pending(&self) -> Result<Vec<Value>> {
        let mut pending = Vec::new();
        for doc in &self.documents {
            if self.current(doc)?.is_none() {
                pending.push(doc.clone());
            }
        }
        Ok(pending)
    }

    pub fn prompt(&self, pending: &[Value]) -> Result<String> {
        let mut selected = Vec::new();
        for doc in pending {
            let path = chapter(doc)?;
            let raw = self.source.chapters.iter().find(|(p, _)| p.replace('\\', "/") == path)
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

    pub(super) fn save_row(&self, doc: &Value, row: &Value, now: f64) -> Result<Value> {
        if row["chapter_path"] != doc["chapter_path"]
            || row["source_hash"] != doc["source_hash"]
            || row["predecessor"] != c::predecessor(&doc["predecessor"])
        {
            return Err("context result identity mismatch".into());
        }
        let path = chapter(doc)?;
        let snapshot = c::make_snapshot(
            path,
            doc["source_hash"].as_str().ok_or("missing source hash")?,
            &self.glossary_hash,
            &row["context"],
            &doc["predecessor"],
            row["semantic_terms"].as_array().ok_or("missing semantic observations")?,
            now,
        )?;
        cache::write(self.rules.project, path, &snapshot)?;
        Ok(snapshot)
    }

    pub(super) fn refresh_conflicts(&self, snapshot: &Value, now: f64) -> Result<usize> {
        let path = chapter(snapshot)?;
        let glossary = translation_context::apply_versioning(
            self.rules.glossary, self.rules.versions, &[path.to_owned()],
            self.rules.project.to_str().ok_or("invalid project path")?,
        )?;
        let rows = c::conflicts(snapshot, &glossary, path);
        cache::conflicts(self.rules.project, path, snapshot, &rows, now)?;
        Ok(rows.len())
    }
}
