//! The normal supervisor owns workers, keys and snapshots for a glossary-only run.
mod failure;
mod task;

use super::{
    snapshot::{wall_time, RuntimeConfig},
    worker::{WorkerContext, WorkerDriver, WorkerExit},
};
use crate::types::{Error, Request, Result};
use fuul_storage_core::queue::Queue;
use serde_json::Value;
use std::time::Duration;

pub struct GlossarySettings {
    pub model_id: String,
    pub request: Value,
    pub prompt_settings: Value,
    pub use_system_instruction: bool,
    pub force_accept: bool,
    pub canonization_batch_size: i64,
    pub allow_provider: bool,
    pub retry_delay: Duration,
    pub max_transient_retries: u32,
}

pub(super) struct GlossaryDriver {
    settings: GlossarySettings,
}

impl GlossaryDriver {
    pub(super) fn new(
        config: &RuntimeConfig,
        settings: GlossarySettings,
        queue: &Queue,
    ) -> Result<Self> {
        let driver = Self { settings };
        let s = &driver.settings;
        if s.model_id.is_empty()
            || !s.request.is_object()
            || !s.prompt_settings.is_object()
            || !matches!(driver.mode(), "supplement" | "update" | "accumulate")
            || !(0..=500).contains(&s.canonization_batch_size)
            || s.retry_delay.is_zero()
            || s.retry_delay > Duration::from_secs(3600)
            || s.max_transient_retries == 0
        {
            return Err(Error::InvalidConfiguration);
        }
        queue
            .validate_glossary_session(config.epub.to_str().ok_or(Error::InvalidConfiguration)?)
            .map_err(|_| Error::InvalidConfiguration)?;
        driver.barrier(queue)?;
        Ok(driver)
    }

    pub(super) fn mode(&self) -> &str {
        self.settings.prompt_settings["glossary_merge_mode"]
            .as_str()
            .unwrap_or("supplement")
    }

    fn barrier(&self, queue: &Queue) -> Result<()> {
        queue
            .enqueue_glossary_canonization(self.settings.canonization_batch_size)
            .map_err(|_| Error::Storage)?;
        Ok(())
    }

    fn request<'a>(&'a self, ctx: &WorkerContext<'a>, settings: &'a Value) -> Request<'a> {
        Request {
            model_id: &self.settings.model_id,
            settings,
            role: "glossary",
            cancel: ctx.control.cancel_signal(),
            drain: ctx.control.drain_signal(),
        }
    }
}

impl WorkerDriver for GlossaryDriver {
    async fn run<'a>(&'a self, ctx: WorkerContext<'a>) -> Result<WorkerExit> {
        let mut retries = failure::Retries::default();
        while !ctx.control.draining() {
            if !ctx
                .lease
                .session
                .pool
                .check(&ctx.lease.key)
                .map_err(|_| Error::Admission)?
            {
                return Ok(WorkerExit::Retire);
            }
            let claim = match ctx.lease.claim_worker_task(
                ctx.queue,
                ctx.worker_id,
                self.request(&ctx, &self.settings.request),
                wall_time()?,
            ) {
                Ok(claim) => claim,
                Err(Error::Cancelled | Error::Draining) => return Ok(WorkerExit::Idle),
                Err(error) => return Err(error),
            };
            let Some(claim) = claim else {
                return Ok(WorkerExit::Idle);
            };
            let result = self.task(&ctx, &claim.task_id).await?;
            if let Some(exit) = retries
                .handle(&ctx, &self.settings, &claim.task_id, result)
                .await?
            {
                return Ok(exit);
            }
            // Covers a terminal failed discovery as well as a normal settlement.
            self.barrier(ctx.queue)?;
        }
        Ok(WorkerExit::Idle)
    }
}

#[cfg(test)]
mod tests;
