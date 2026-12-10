//! Repeat only progress-making owned processor steps.
use super::{
    progress::{released, RunState},
    ProjectDriver,
};
use crate::{
    session_runtime::{
        snapshot::wall_time,
        worker::{WorkerContext, WorkerExit},
    },
    types::{Error, Result},
    worker_lifecycle::FailureSettings,
};
use fuul_storage_core::queue::Finalization;
use serde_json::{json, Value};

mod admit;
mod prepare;
mod shape;

impl ProjectDriver {
    async fn step(
        &self,
        ctx: &WorkerContext<'_>,
        owned: &Finalization,
        warnings: i64,
    ) -> Result<Value> {
        if !self.settings.allow_provider && !self.local_only_allowed(owned.payload())? {
            return Ok(json!({"status":"LOCAL_ONLY_BLOCKED"}));
        }
        let prepared = self.prepare(owned)?;
        let context = self.bindings()?;
        let now = wall_time()?;
        let input = self.input(
            owned.parent(),
            ctx.worker_id,
            self.request(ctx),
            &prepared,
            &context,
            now,
        );
        let options = FailureSettings {
            chunk_on_error: !prepared.emergency.is_empty(),
            fresh_budget_ok: self.fresh_budget(ctx)?,
            network_warnings: warnings,
            emergency_ids: &prepared.emergency,
            now,
        };
        ctx.lease
            .process_worker_step(ctx.queue, input, options, &mut |_| {})
            .await
    }

    pub(super) async fn run_claim(
        &self,
        ctx: &WorkerContext<'_>,
        task: &str,
        state: &mut RunState,
    ) -> Result<Option<WorkerExit>> {
        while !ctx.control.draining() {
            let owned = ctx
                .queue
                .finalization_view(task, ctx.worker_id)
                .map_err(|_| Error::Storage)?
                .ok_or(Error::Storage)?;
            let result = self.step(ctx, &owned, state.warnings).await?;
            // Registration is already committed. Audit failures must not
            // turn a completed translation into a retry of the provider.
            self.audit_after_step(ctx, owned.payload(), &result).await;
            if let Some(exit) = state.task_result(ctx, &self.settings, &result).await? {
                return Ok(Some(exit));
            }
            let status = result["status"].as_str().unwrap_or("");
            let after = ctx
                .queue
                .finalization_view(task, ctx.worker_id)
                .map_err(|_| Error::Storage)?;
            match after {
                None if released(status) => return Ok(None),
                Some(next)
                    if next != owned
                        && matches!(status, "BATCH_PAID" | "CHUNK_PAID" | "SPLIT_PENDING") => {}
                _ => return Ok(Some(WorkerExit::Blocked)),
            }
        }
        Ok(Some(WorkerExit::Idle))
    }
}
