//! Local-only guard and actual selected model's fresh-retry budget.
use super::super::ProjectDriver;
use crate::{
    quota::Quota,
    session_runtime::worker::WorkerContext,
    types::{Error, Result},
};
use fuul_storage_core::quality_store::QualityStore;
use serde_json::Value;

impl ProjectDriver {
    pub(super) fn local_only_allowed(&self, payload: &Value) -> Result<bool> {
        let allowed = match payload[0].as_str() {
            Some("epub") => payload[3]["recovery_checkpoint"]["mode"] == "coverage_v2",
            Some("epub_batch") => payload[3]["recovery_checkpoint"]["mode"] == "batch_html_v1",
            Some("epub_chunk") => payload[8]["recovery_checkpoint"]["mode"] == "coverage_v2",
            Some("repair_verify_task") => {
                let id = payload[1].as_i64().ok_or(Error::InvalidConfiguration)?;
                let store = QualityStore::open(&self.project).map_err(|_| Error::Storage)?;
                let row = store
                    .repair_candidate(id)
                    .map_err(|_| Error::Storage)?
                    .ok_or(Error::InvalidConfiguration)?;
                matches!(
                    row["verification_status"].as_str(),
                    Some("accepted" | "rejected" | "review_required")
                ) || store
                    .prepare_repair_verification(id)
                    .map_err(|_| Error::Storage)?
                    .and_then(|verification| verification.verified())
                    .is_some()
            }
            _ => false,
        };
        Ok(allowed)
    }

    pub(super) fn fresh_budget(&self, ctx: &WorkerContext<'_>) -> Result<bool> {
        if !self.settings.fresh_retry || !self.settings.allow_provider {
            return Ok(false);
        }
        let session = ctx.lease.session;
        let model = session
            .models
            .select(&session.provider, &self.settings.model_id)?;
        match Quota::new(
            session.ledger.clone(),
            &session.provider,
            &ctx.lease.key,
            session.model(&model)?,
            "translation",
        )
        .check()
        {
            Ok(()) => Ok(true),
            Err(Error::Budget { .. }) => Ok(false),
            Err(error) => Err(error),
        }
    }
}
