//! Exact mapped draft guard before generation and after its paid response.
use super::AuditLocation;
use crate::{
    quality_store::{QualityStore, RepairDraft},
    settings_io, Result,
};
use fuul_source_core::epub_batch::BatchGlossary;
use serde_json::Value;

impl AuditLocation<'_> {
    pub fn prepare_repair(&self, revision: i64) -> Result<Option<RepairDraft>> {
        let target = self.target()?;
        let _lock = settings_io::lock(&target.map)?;
        let store = QualityStore::open(&target.root)?;
        let Some(snapshot) = store.audit_snapshot(revision)? else {
            return Ok(None);
        };
        if !matches!(
            snapshot.row()["quality_status"].as_str(),
            Some("rejected" | "review_required")
        ) || snapshot.provenance().is_empty()
            || store.has_repair_candidate(revision)?
            || !self.current(&target, &snapshot)?
        {
            return Ok(None);
        }
        store.prepare_repair(revision)
    }

    pub fn persist_repair(
        &self,
        draft: &RepairDraft,
        changes: &Value,
        context: &BatchGlossary<'_>,
        now: f64,
    ) -> Result<Option<Value>> {
        let target = self.target()?;
        let _lock = settings_io::lock(&target.map)?;
        let mut store = QualityStore::open(&target.root)?;
        let Some(snapshot) = store.audit_snapshot(draft.revision_id())? else {
            return Ok(None);
        };
        if !self.current(&target, &snapshot)? {
            return Ok(None);
        }
        store
            .save_repair_candidate(draft, changes, context, now)
            .map(Some)
    }
}
