//! Concrete owned project worker. Retain all unsupported work, never fake a
//! completed task. Provider starts are still admitted by the original executor.
mod context;
mod progress;
mod step;

use super::{
    snapshot::{wall_time, RuntimeConfig},
    worker::{WorkerContext, WorkerDriver, WorkerExit},
};
use crate::{
    debt_dispatch::ScopedDebtDispatch,
    types::{Error, Request, Result},
};
use fuul_source_core::{chapter_context::sha, epub_import};
use fuul_storage_core::queue::{AssemblyTarget, Queue};
use serde_json::{json, Value};
use std::{collections::HashMap, path::PathBuf, time::Duration};

pub struct ProjectSettings {
    pub model_id: String,
    pub request: Value,
    pub custom_prompt: String,
    pub output_directory: PathBuf,
    pub suffix: String,
    pub provider: String,
    pub provider_suffixes: Value,
    pub overwrite: bool,
    /// Explicit local-only resume disables all new provider requests.
    pub allow_provider: bool,
    pub glossary: Vec<(String, Value)>,
    pub versions: Vec<(String, Value)>,
    pub authority: Value,
    pub snapshots: Value,
    pub context_enabled: bool,
    pub advisory_limit: i64,
    pub split_soft_target: Option<usize>,
    pub chunk_on_error: bool,
    pub fresh_retry: bool,
    pub retry_delay: Duration,
    pub max_transient_retries: u32,
}

pub(super) struct ProjectDriver {
    project: PathBuf,
    epub: String,
    numbers: HashMap<String, i64>,
    settings: ProjectSettings,
}

impl ProjectDriver {
    pub fn new(config: &RuntimeConfig, settings: ProjectSettings) -> Result<Self> {
        settings.validate()?;
        let epub = config.epub.to_str().ok_or(Error::InvalidConfiguration)?.to_owned();
        let chapters = epub_import::inspect_epub(&config.epub).map_err(|_| Error::Storage)?;
        let numbers = chapters.into_iter().enumerate().map(|(index, chapter)| {
            (chapter.internal_path, i64::try_from(index).unwrap_or(i64::MAX).saturating_add(1))
        }).collect();
        Ok(Self { project: config.project.clone(), epub, numbers, settings })
    }

    fn request<'a>(&'a self, ctx: &WorkerContext<'a>) -> Request<'a> {
        Request {
            model_id: &self.settings.model_id,
            settings: &self.settings.request,
            role: "translation",
            cancel: ctx.control.cancel_signal(),
            drain: ctx.control.drain_signal(),
        }
    }

    async fn recover(&self, ctx: &WorkerContext<'_>, state: &mut progress::RunState) -> Result<Option<WorkerExit>> {
        let view = ctx.queue.recovery_view(false).map_err(|_| Error::Storage)?;
        if view["summary"]["pending_count"].as_i64().unwrap_or(0) == 0 || view["primary_active"] == true {
            return Ok(Some(WorkerExit::Idle));
        }
        if !self.settings.allow_provider {
            return Ok(Some(WorkerExit::Blocked));
        }
        // Final debt drain only. Intermediate safety budget/owner policy is
        // not connected; do not pretend a multi-pack dispatch is one pack.
        let context = |pack: &Value| self.debt_context(pack);
        let report = ctx.lease.process_debts_scoped(
            ctx.queue,
            ScopedDebtDispatch { worker: ctx.worker_id, request: self.request(ctx), context: &context },
            &mut |_| {},
        ).await?;
        if report.claimed == 0 {
            return Ok(Some(WorkerExit::Idle));
        }
        if let Some(stop) = report.stop {
            return state.debt_stop(ctx, &self.settings, &stop).await;
        }
        state.reset();
        Ok(None)
    }
}

impl ProjectSettings {
    fn validate(&self) -> Result<()> {
        if self.model_id.is_empty() || self.provider.is_empty() || self.suffix.is_empty()
            || !self.request.is_object() || !self.provider_suffixes.is_object()
            || self.provider_suffixes[&self.provider] != self.suffix
            || self.split_soft_target.is_some_and(|target| !(1..=80).contains(&target))
            || self.retry_delay.is_zero() || self.retry_delay > Duration::from_secs(3600)
            || self.max_transient_retries == 0
            || !matches!(self.authority["status"].as_str(), Some("READY" | "READY_WITH_WARNINGS" | "EMPTY_EXPECTED"))
        {
            return Err(Error::InvalidConfiguration);
        }
        Ok(())
    }
}

impl WorkerDriver for ProjectDriver {
    async fn run<'a>(&'a self, ctx: WorkerContext<'a>) -> Result<WorkerExit> {
        let mut state = progress::RunState::default();
        while !ctx.control.draining() {
            if !ctx.lease.session.pool.check(&ctx.lease.key).map_err(|_| Error::Admission)? {
                return Ok(WorkerExit::Retire);
            }
            let claim = match ctx.lease.claim_worker_task(ctx.queue, ctx.worker_id, self.request(&ctx), wall_time()?) {
                Ok(claim) => claim,
                Err(Error::Cancelled | Error::Draining) => return Ok(WorkerExit::Idle),
                Err(error) => return Err(error),
            };
            let exit = if let Some(claim) = claim {
                self.run_claim(&ctx, &claim.task_id, &mut state).await?
            } else {
                self.recover(&ctx, &mut state).await?
            };
            if let Some(exit) = exit {
                return Ok(exit);
            }
        }
        Ok(WorkerExit::Idle)
    }

    fn finish(&self, queue: &Queue) -> Result<()> {
        for set in queue.ready_chunk_sets().map_err(|_| Error::Storage)? {
            if set.epub() != self.epub || !self.settings.provider_suffixes[set.provider()].is_string() {
                return Err(Error::InvalidConfiguration);
            }
            let identity = sha(&json!(["assembled", set.task_ids()]).to_string());
            let id = format!("fuul-assembled:{identity}");
            queue.assemble_chunks(&set, AssemblyTarget {
                project: &self.project,
                output_directory: &self.settings.output_directory,
                provider_suffixes: &self.settings.provider_suffixes,
                completed_id: &id,
                overwrite: self.settings.overwrite,
                now: wall_time()?,
            }).map_err(|_| Error::Storage)?.ok_or(Error::Storage)?;
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests;
