//! One owned glossary task; restore paid data before any new admission.
use super::GlossaryDriver;
use crate::{
    glossary_worker::{GlossaryReport, GlossaryRequest},
    session_runtime::{snapshot::wall_time, worker::WorkerContext},
    types::{Error, Result},
    worker_dispatch,
};
use serde_json::{json, Value};

impl GlossaryDriver {
    pub(super) async fn task(&self, ctx: &WorkerContext<'_>, task: &str) -> Result<Value> {
        let Some(owned) = ctx
            .queue
            .finalization_view(task, ctx.worker_id)
            .map_err(|_| Error::Storage)?
        else {
            return Ok(json!({"status":"STALE_OWNER"}));
        };
        if let Some(report) = GlossaryReport::restore(owned)? {
            return report.persist(ctx.queue, wall_time()?);
        }
        if !self.settings.allow_provider {
            return Ok(json!({"status":"LOCAL_ONLY_BLOCKED"}));
        }
        let history = ctx.queue.history(task).map_err(|_| Error::Storage)?;
        let attempts = history["total_count"].as_u64().ok_or(Error::Storage)?;
        let mut settings = self.settings.request.clone();
        settings["stream"] =
            worker_dispatch::strategy("glossary_batch_task", attempts)?["stream"].clone();
        let request = GlossaryRequest {
            task,
            worker: ctx.worker_id,
            request: self.request(ctx, &settings),
            prompt_settings: &self.settings.prompt_settings,
            use_system_instruction: self.settings.use_system_instruction,
            force_accept: self.settings.force_accept,
            canonization_batch_size: self.settings.canonization_batch_size,
            canonization_context: None,
        };
        let report = match ctx
            .lease
            .request_glossary(ctx.queue, request, &mut |_| {})
            .await
        {
            Ok(Some(report)) => report,
            Ok(None) => return Ok(json!({"status":"STALE_OWNER"})),
            Err(Error::Cancelled | Error::Draining) => return Ok(json!({"status":"STOP"})),
            Err(Error::Transport) => {
                return Ok(json!({"status":"PROVIDER_STOP","attempt":{"kind":"NETWORK"}}))
            }
            Err(Error::Budget { remaining, .. }) => {
                return Ok(json!({"status":"PROVIDER_STOP",
                "attempt":{"kind":"REQUEST_BUDGET","remaining":remaining}}))
            }
            Err(error) => return Err(error),
        };
        if report.status() != "GLOSSARY_REPLY_READY" {
            return Ok(json!({"status":report.status(),"attempt":report.attempt()}));
        }
        let Some(retained) = report.retain(ctx.queue)? else {
            return Ok(json!({"status":"STALE_OWNER"}));
        };
        retained.persist(ctx.queue, wall_time()?)
    }
}
