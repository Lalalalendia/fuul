//! Bound noncountable retry loops; no spin on a non-progressing checkpoint.
use super::config::ProjectSettings;
use crate::{
    session_runtime::worker::{WorkerContext, WorkerExit},
    types::{Error, Result},
};
use serde_json::Value;
use std::time::Duration;

#[derive(Default)]
pub(super) struct RunState {
    pub warnings: i64,
    transient: u32,
}

pub(super) fn retryable(status: &str) -> bool {
    matches!(
        status,
        "REQUEUED_COUNTABLE" | "REQUEUED_FRESH_ONCE" | "REQUEUED_NON_COUNTABLE"
    )
}

pub(super) fn released(status: &str) -> bool {
    matches!(
        status,
        "COMPLETED"
            | "CHUNK_COMPLETED"
            | "BATCH_SETTLED"
            | "DEFERRED"
            | "SPLIT_PENDING"
            | "PERMANENT_FAILURE"
            | "EMERGENCY_SPLIT"
            | "QUALITY_VERIFIED"
            | "QUALITY_PENDING_VERIFY"
            | "QUALITY_REJECTED"
            | "QUALITY_ALREADY_TERMINAL"
    ) || retryable(status)
}

impl RunState {
    pub fn reset(&mut self) {
        self.warnings = 0;
        self.transient = 0;
    }

    pub async fn pause(
        &mut self,
        ctx: &WorkerContext<'_>,
        settings: &ProjectSettings,
        delay: &Value,
    ) -> Option<WorkerExit> {
        self.transient = self.transient.saturating_add(1);
        if self.transient >= settings.max_transient_retries {
            return Some(WorkerExit::Blocked);
        }
        let extra = delay
            .as_f64()
            .filter(|v| v.is_finite() && *v >= 0.0)
            .unwrap_or(0.0);
        if extra > 3600.0 {
            return Some(WorkerExit::Blocked);
        }
        let mut remaining = settings.retry_delay.max(Duration::from_secs_f64(extra));
        while !remaining.is_zero() {
            if ctx.control.draining() {
                return Some(WorkerExit::Idle);
            }
            let interval = remaining.min(Duration::from_millis(100));
            tokio::time::sleep(interval).await;
            remaining -= interval;
        }
        None
    }

    pub async fn task_result(
        &mut self,
        ctx: &WorkerContext<'_>,
        settings: &ProjectSettings,
        result: &Value,
    ) -> Result<Option<WorkerExit>> {
        if result["decision"]["session_action"] == "CANCEL_SESSION" {
            return Ok(Some(WorkerExit::CancelSession));
        }
        if ctx.control.draining() {
            return Ok(Some(WorkerExit::Idle));
        }
        if result["status"] == "WORKER_STOPPED" {
            let usable = ctx
                .lease
                .session
                .pool
                .check(&ctx.lease.key)
                .map_err(|_| Error::Admission)?;
            return Ok(Some(if usable {
                WorkerExit::Blocked
            } else {
                WorkerExit::Retire
            }));
        }
        if result["status"] == "REQUEUED_NON_COUNTABLE" {
            self.warnings = result["decision"]["network_warnings"]
                .as_i64()
                .unwrap_or(self.warnings);
            return Ok(self
                .pause(
                    ctx,
                    settings,
                    &result["processor_result"]["attempt"]["delay_seconds"],
                )
                .await);
        }
        self.reset();
        Ok(None)
    }

    pub async fn debt_stop(
        &mut self,
        ctx: &WorkerContext<'_>,
        settings: &ProjectSettings,
        stop: &Value,
    ) -> Result<Option<WorkerExit>> {
        if ctx.control.draining() {
            return Ok(Some(WorkerExit::Idle));
        }
        match stop["kind"].as_str() {
            Some("REQUEST_BUDGET" | "QUOTA_EXCEEDED" | "AUTHENTICATION") => {
                ctx.lease.exhaust()?;
                Ok(Some(WorkerExit::Retire))
            }
            Some("NETWORK" | "PROVIDER_UNAVAILABLE" | "TRANSPORT_STALLED" | "TEMPORARY_LIMIT") => {
                Ok(self.pause(ctx, settings, &stop["delay_seconds"]).await)
            }
            _ => Ok(Some(WorkerExit::Blocked)),
        }
    }
}
