//! Original worker error policy, bounded transient retries and key rotation.
use crate::{
    session_runtime::{
        snapshot::wall_time,
        worker::{WorkerContext, WorkerExit},
    },
    types::{Error, Result},
    worker_lifecycle::FailureSettings,
};
use serde_json::{json, Value};
use std::time::Duration;

#[derive(Clone, Copy)]
pub(super) struct RetryOptions<'a> {
    pub model_id: &'a str,
    pub retry_delay: Duration,
    pub max_transient_retries: u32,
}

#[derive(Default)]
pub(super) struct Retries {
    warnings: i64,
    transient: u32,
}

impl Retries {
    pub(super) async fn handle(
        &mut self,
        ctx: &WorkerContext<'_>,
        settings: &RetryOptions<'_>,
        task: &str,
        result: Value,
    ) -> Result<Option<WorkerExit>> {
        match result["status"].as_str() {
            Some(
                "GLOSSARY_DISCOVERY_SETTLED"
                | "GLOSSARY_CANONIZATION_SETTLED"
                | "CONTEXT_SETTLED"
                | "RAW_TEXT_SETTLED",
            ) => {
                *self = Self::default();
                Ok(None)
            }
            Some("STOP") => Ok(Some(WorkerExit::Idle)),
            Some(
                "PROVIDER_STOP"
                | "GLOSSARY_INVALID_REPLY"
                | "CONTEXT_INVALID_REPLY"
                | "CONTEXT_INCOMPLETE"
                | "RAW_TEXT_INVALID_REPLY",
            ) => self.failure(ctx, settings, task, &result).await,
            _ => Ok(Some(WorkerExit::Blocked)),
        }
    }

    async fn failure(
        &mut self,
        ctx: &WorkerContext<'_>,
        settings: &RetryOptions<'_>,
        task: &str,
        result: &Value,
    ) -> Result<Option<WorkerExit>> {
        if ctx.control.draining() {
            return Ok(Some(WorkerExit::Idle));
        }
        let Some(claim) = ctx
            .queue
            .worker_failure_claim(task, ctx.worker_id)
            .map_err(|_| Error::Storage)?
        else {
            return Ok(Some(WorkerExit::Blocked));
        };
        let attempt = &result["attempt"];
        let error = if matches!(
            result["status"].as_str(),
            Some(
                "GLOSSARY_INVALID_REPLY"
                    | "CONTEXT_INVALID_REPLY"
                    | "CONTEXT_INCOMPLETE"
                    | "RAW_TEXT_INVALID_REPLY"
            )
        ) {
            json!({"kind":"VALIDATION"})
        } else {
            attempt.clone()
        };
        let model = attempt["model_id"].as_str().unwrap_or(settings.model_id);
        let settled = ctx.lease.commit_worker_failure(
            ctx.queue,
            &claim,
            model,
            &error,
            FailureSettings {
                chunk_on_error: false,
                fresh_budget_ok: false,
                network_warnings: self.warnings,
                emergency_ids: &[],
                now: wall_time()?,
            },
        )?;
        if settled["decision"]["session_action"] == "CANCEL_SESSION" {
            return Ok(Some(WorkerExit::CancelSession));
        }
        match settled["status"].as_str() {
            Some("WORKER_STOPPED") => {
                let usable = ctx
                    .lease
                    .session
                    .pool
                    .check(&ctx.lease.key)
                    .map_err(|_| Error::Admission)?;
                Ok(Some(if usable {
                    WorkerExit::Blocked
                } else {
                    WorkerExit::Retire
                }))
            }
            Some("REQUEUED_NON_COUNTABLE") => {
                self.warnings = settled["decision"]["network_warnings"]
                    .as_i64()
                    .unwrap_or(self.warnings);
                Ok(self.pause(ctx, settings, &attempt["delay_seconds"]).await)
            }
            Some("PERMANENT_FAILURE" | "REQUEUED_COUNTABLE") => {
                *self = Self::default();
                Ok(None)
            }
            _ => Ok(Some(WorkerExit::Blocked)),
        }
    }

    async fn pause(
        &mut self,
        ctx: &WorkerContext<'_>,
        settings: &RetryOptions<'_>,
        delay: &Value,
    ) -> Option<WorkerExit> {
        self.transient = self.transient.saturating_add(1);
        let seconds = delay
            .as_f64()
            .filter(|v| v.is_finite() && *v >= 0.0)
            .unwrap_or(0.0);
        if self.transient >= settings.max_transient_retries || seconds > 3600.0 {
            return Some(WorkerExit::Blocked);
        }
        let mut remaining = settings.retry_delay.max(Duration::from_secs_f64(seconds));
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
}
