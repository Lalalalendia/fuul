//! Keep exact project map/source guards out of the provider protocol.
use super::RepairGeneration;
use crate::types::{Error, Result};
use fuul_source_core::epub_batch::BatchGlossary;
use fuul_storage_core::epub_project::audit::AuditLocation;
use serde_json::{json, Value};

impl RepairGeneration {
    pub(crate) fn persist_mapped(
        &self,
        location: &AuditLocation<'_>,
        context: &BatchGlossary<'_>,
        now: f64,
    ) -> Result<Value> {
        match &self.replacements {
            Some(changes) => location
                .persist_repair(&self.draft, changes, context, now)
                .map_err(|_| Error::Storage)
                .map(|r| r.unwrap_or_else(|| json!({"status":"STALE_DRAFT"}))),
            None => Ok(self.result.clone()),
        }
    }
}
