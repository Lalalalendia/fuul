//! Single managed worker step, without a hidden provider retry loop.
use crate::{
    session::KeyLease,
    types::{Error, Request, Result},
    worker_dispatch::WorkerStep,
};
use fuul_storage_core::queue::{Claim, Queue};
use serde_json::{json, Value};

mod failure;
pub use failure::FailureSettings;

fn app_error(error: &Error) -> Option<Value> {
    match error {
        Error::Transport => Some(json!({"kind":"NETWORK"})),
        Error::Budget { remaining, .. } => {
            Some(json!({"kind":"REQUEST_BUDGET","remaining":remaining}))
        }
        _ => None,
    }
}

fn model<'a>(result: &'a Value, fallback: &'a str) -> &'a str {
    result["attempt"]["model_id"].as_str().unwrap_or(fallback)
}

impl KeyLease<'_> {
    /// Refuse new work during shutdown or with an earlier active claim.
    pub fn claim_worker_task(
        &self,
        queue: &Queue,
        worker: &str,
        request: Request<'_>,
        now: f64,
    ) -> Result<Option<Claim>> {
        request.allowed()?;
        if !now.is_finite() {
            return Err(Error::InvalidConfiguration);
        }
        if !self
            .session
            .pool
            .check(&self.key)
            .map_err(|_| Error::Admission)?
        {
            return Err(Error::Admission);
        }
        let claim = queue
            .claim_worker_task(worker)
            .map_err(|_| Error::Storage)?;
        if let Err(error) = request.allowed() {
            queue.rescue(worker, now).map_err(|_| Error::Storage)?;
            return Err(error);
        }
        Ok(claim)
    }

    /// Run one processor step and settle a provider stop or failed residual
    /// batch. Local blockers remain explicit, with paid checkpoints intact.
    pub async fn process_worker_step(
        &self,
        queue: &Queue,
        input: WorkerStep<'_>,
        options: FailureSettings<'_>,
        observer: &mut (dyn FnMut(Value) + Send),
    ) -> Result<Value> {
        let local = &input.primary.publication.local;
        let (id, worker, requested) = (local.parent, local.worker, input.primary.request.model_id);
        let result = match self.dispatch_task_step(queue, input, observer).await {
            Ok(result) => result,
            Err(Error::Cancelled | Error::Draining) => {
                return self.stop_worker(queue, worker, options.now)
            }
            Err(error) => {
                let Some(failure) = app_error(&error) else {
                    return Err(error);
                };
                json!({"status":"PROVIDER_STOP","attempt":failure})
            }
        };
        let Some(error) = failure::processor_error(&result) else {
            return Ok(result);
        };
        let Some(claim) = queue
            .worker_failure_claim(id, worker)
            .map_err(|_| Error::Storage)?
        else {
            return Ok(json!({"status":"STALE_OWNER"}));
        };
        let selected = model(&result, requested);
        let mut settled = self.commit_worker_failure(queue, &claim, selected, &error, options)?;
        settled["processor_result"] = result;
        Ok(settled)
    }

    /// Explicit shutdown after execution stops. Manager releases the key
    /// lease and recovery-policy owner separately.
    pub fn stop_worker(&self, queue: &Queue, worker: &str, now: f64) -> Result<Value> {
        let (tasks, debts) = queue.rescue(worker, now).map_err(|_| Error::Storage)?;
        Ok(json!({"status":"WORKER_STOPPED","rescued_tasks":tasks,"rescued_debts":debts}))
    }
}

#[cfg(test)]
mod tests;
