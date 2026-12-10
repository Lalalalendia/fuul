//! Run chapter-context tasks through the existing bounded session runtime.
mod config;
mod task;

use super::{
    snapshot::wall_time,
    worker::{
        service_retry::{Retries, RetryOptions},
        WorkerContext, WorkerDriver, WorkerExit,
    },
};
use crate::types::{Error, Result};
pub(super) use config::ContextDriver;
pub use config::ContextSettings;

impl WorkerDriver for ContextDriver {
    async fn run<'a>(&'a self, ctx: WorkerContext<'a>) -> Result<WorkerExit> {
        let mut retries = Retries::default();
        let retry = RetryOptions {
            model_id: &self.settings.model_id,
            retry_delay: self.settings.retry_delay,
            max_transient_retries: self.settings.max_transient_retries,
        };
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
            if let Some(exit) = retries.handle(&ctx, &retry, &claim.task_id, result).await? {
                return Ok(exit);
            }
        }
        Ok(WorkerExit::Idle)
    }
}
