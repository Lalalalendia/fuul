//! Original worker task factory and stream retry strategy. Execute one
//! owned processor step; no hidden retry, session loop or remote publication.
use crate::{
    chapter_primary::PrimaryChapter,
    session::KeyLease,
    types::{Error, Request, Result},
};
use fuul_storage_core::queue::Queue;
use serde_json::{json, Value};

mod epub;
mod shape;
mod strategy;
pub use shape::WorkerStep;
pub use strategy::strategy;
use strategy::Strategy;

impl KeyLease<'_> {
    /// Read the actual current task payload and history, never a caller's
    /// cached task type. One worker generation must execute steps serially.
    pub async fn dispatch_task_step(
        &self,
        queue: &Queue,
        input: WorkerStep<'_>,
        observer: &mut (dyn FnMut(Value) + Send),
    ) -> Result<Value> {
        let p = &input.primary.publication;
        if input.primary.request.cancel.is_cancelled() {
            return Err(Error::Cancelled);
        }
        let Some(owned) = queue
            .finalization_view(p.local.parent, p.local.worker)
            .map_err(|_| Error::Storage)?
        else {
            return Ok(json!({"status":"STALE_OWNER"}));
        };
        let task = owned.payload()[0]
            .as_str()
            .ok_or(Error::InvalidConfiguration)?;
        let history = queue.history(owned.parent()).map_err(|_| Error::Storage)?;
        let failures = history["total_count"]
            .as_u64()
            .ok_or(Error::InvalidConfiguration)?;
        let strategy = Strategy::choose(task, failures)?;
        if !strategy.kind.available() {
            return Ok(json!({"status":"PROCESSOR_NOT_PORTED","task_type":task,
                "worker_strategy":strategy.data()}));
        }
        if strategy.kind.epub() && owned.payload()[1].as_str() != Some(input.epub) {
            return Err(Error::InvalidConfiguration);
        }
        if queue
            .finalization_view(p.local.parent, p.local.worker)
            .map_err(|_| Error::Storage)?
            .as_ref()
            != Some(&owned)
        {
            return Ok(json!({"status":"STALE_OWNER"}));
        }
        let mut settings = input.primary.request.settings.clone();
        if !settings.is_object() {
            return Err(Error::InvalidConfiguration);
        }
        settings["stream"] = json!(strategy.stream);
        let WorkerStep {
            primary,
            epub,
            context,
            completed_ids,
            split,
        } = input;
        let primary = PrimaryChapter {
            request: Request {
                settings: &settings,
                ..primary.request
            },
            ..primary
        };
        let mut result = epub::run(
            self,
            queue,
            &owned,
            strategy.kind,
            WorkerStep {
                primary,
                epub,
                context,
                completed_ids,
                split,
            },
            observer,
        )
        .await?;
        result["worker_strategy"] = strategy.data();
        Ok(result)
    }
}
