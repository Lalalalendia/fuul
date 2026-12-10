//! Concrete owned project worker. Retain all unsupported work, never fake a
//! completed task. Provider starts are still admitted by the original executor.
mod assembly;
mod audit;
mod audit_stats;
pub mod config;
mod context;
mod progress;
mod recovery;
mod service;
mod step;

use audit_stats::AuditStats;
use config::ProjectSettings;

use super::{
    snapshot::{wall_time, RuntimeConfig},
    worker::{WorkerContext, WorkerDriver, WorkerExit},
};
use crate::types::{Error, Request, Result};
use fuul_source_core::epub_import;
use fuul_storage_core::queue::Queue;
use std::{collections::HashMap, path::PathBuf};

pub(super) struct ProjectDriver {
    project: PathBuf,
    epub: String,
    numbers: HashMap<String, i64>,
    settings: ProjectSettings,
    audit: AuditStats,
}

impl ProjectDriver {
    pub fn new(config: &RuntimeConfig, settings: ProjectSettings) -> Result<Self> {
        settings.validate()?;
        let epub = config
            .epub
            .to_str()
            .ok_or(Error::InvalidConfiguration)?
            .to_owned();
        let chapters = epub_import::inspect_epub(&config.epub).map_err(|_| Error::Storage)?;
        let numbers = chapters
            .into_iter()
            .enumerate()
            .map(|(index, chapter)| {
                (
                    chapter.internal_path,
                    i64::try_from(index).unwrap_or(i64::MAX).saturating_add(1),
                )
            })
            .collect();
        let audit = Self::load_quality_work(config, &settings)?;
        Ok(Self {
            project: config.project.clone(),
            epub,
            numbers,
            settings,
            audit,
        })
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
}

impl WorkerDriver for ProjectDriver {
    async fn run<'a>(&'a self, ctx: WorkerContext<'a>) -> Result<WorkerExit> {
        let mut state = progress::RunState::default();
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
                self.request(&ctx),
                wall_time()?,
            ) {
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
        self.finish_chunks(queue)
    }

    fn has_auxiliary_work(&self) -> bool {
        self.audit.has_work()
    }

    fn report(&self) -> serde_json::Value {
        self.audit.report(self.settings.semantic_audit_enabled)
    }
}

#[cfg(test)]
mod tests;
