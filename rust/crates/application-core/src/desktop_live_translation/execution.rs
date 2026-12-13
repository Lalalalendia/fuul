//! Shared execution and chapter-level no-repeat fence.
use super::{guard, plan::Plan};
use crate::{
    database_translation::{DatabaseChapterJob, DatabasePrimarySettings},
    session::KeyLease,
    types::Request,
};
use fuul_provider_core::transport::Cancellation;
use fuul_storage_core::Result;
use serde_json::Value;

impl Plan {
    pub async fn execute(&self, job: &DatabaseChapterJob, now: f64) -> Result<Value> {
        self.config.verify_job(job)?;
        self.verify_glossary()?;
        let session = self.open_session()?;
        let lease = session.lease_key()?.ok_or("no eligible Gemini key")?;
        self.execute_with_lease(job, now, &lease).await
    }

    pub async fn execute_with_lease(
        &self,
        job: &DatabaseChapterJob,
        now: f64,
        lease: &KeyLease<'_>,
    ) -> Result<Value> {
        self.config.verify_job(job)?;
        self.verify_glossary()?;
        if !lease.matches_key_hash(self.key_hash()) {
            return Err("live worker key differs from approved assignment".into());
        }
        let cancel = Cancellation::default();
        let drain = Cancellation::default();
        let input = job.primary_input(DatabasePrimarySettings {
            request: Request {
                model_id: &self.config.model_id,
                settings: &self.config.request,
                role: "translation",
                cancel: &cancel,
                drain: &drain,
            },
            custom_prompt: &self.config.custom_prompt,
            glossary_context: &self.config.glossary_context,
            glossary: &self.config.glossary,
            now,
        });
        // Persist intent before entering any provider-start path. This guard
        // is not removed even on a local error or a completed response.
        guard::record(
            &self.root,
            self.key,
            job,
            &self.config.model_id,
            self.batch_review.as_deref(),
        )?;
        let result = lease
            .process_primary_chapter_checkpointed(
                job.queue(),
                input,
                &job.workspace().join("primary_coverage.db"),
                &mut |_| {},
            )
            .await;
        job.save_checkpoint()?;
        let result = result?;
        guard::outcome(job.workspace(), &result)?;
        Ok(result)
    }
}
