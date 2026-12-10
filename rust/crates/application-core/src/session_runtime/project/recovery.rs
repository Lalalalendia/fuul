//! Final debt drain with project-scoped recovery context.
use super::{progress::RunState, ProjectDriver};
use crate::{
    debt_dispatch::ScopedDebtDispatch,
    session_runtime::worker::{WorkerContext, WorkerExit},
    types::{Error, Result},
};
use serde_json::Value;

impl ProjectDriver {
    pub(super) async fn recover(
        &self,
        ctx: &WorkerContext<'_>,
        state: &mut RunState,
    ) -> Result<Option<WorkerExit>> {
        let view = ctx.queue.recovery_view(false).map_err(|_| Error::Storage)?;
        if view["primary_active"] == true {
            return Ok(Some(WorkerExit::Idle));
        }
        if view["summary"]["pending_count"].as_i64().unwrap_or(0) == 0 {
            return self.quality_service_step(ctx).await;
        }
        if !self.settings.allow_provider {
            return Ok(Some(WorkerExit::Blocked));
        }
        // Final debt drain only. Intermediate safety budget/owner policy is
        // not connected; do not pretend a multi-pack dispatch is one pack.
        let context = |pack: &Value| self.debt_context(pack);
        let report = ctx
            .lease
            .process_debts_scoped(
                ctx.queue,
                ScopedDebtDispatch {
                    worker: ctx.worker_id,
                    request: self.request(ctx),
                    context: &context,
                },
                &mut |_| {},
            )
            .await?;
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
