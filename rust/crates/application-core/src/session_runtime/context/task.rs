//! Use original streaming retry strategy and one owned context step.
use super::config::ContextDriver;
use crate::{
    context_worker::ContextRequest,
    session_runtime::{snapshot::wall_time, worker::WorkerContext},
    types::{Error, Result},
    worker_dispatch,
};
use serde_json::{json, Value};

impl ContextDriver {
    pub(super) async fn task(&self, ctx: &WorkerContext<'_>, task: &str) -> Result<Value> {
        let history = ctx.queue.history(task).map_err(|_| Error::Storage)?;
        let attempts = history["total_count"].as_u64().ok_or(Error::Storage)?;
        let mut settings = self.settings.request.clone();
        settings["stream"] =
            worker_dispatch::strategy("chapter_context_task", attempts)?["stream"].clone();
        let input = ContextRequest {
            task,
            worker: ctx.worker_id,
            request: self.request(ctx, &settings),
            rules: self.rules(),
            allow_provider: self.settings.allow_provider,
            now: wall_time()?,
        };
        match ctx
            .lease
            .process_context_task(ctx.queue, input, &mut |_| {})
            .await
        {
            Ok(result) => Ok(result),
            Err(Error::Cancelled | Error::Draining) => Ok(json!({"status":"STOP"})),
            Err(Error::Transport) => {
                Ok(json!({"status":"PROVIDER_STOP","attempt":{"kind":"NETWORK"}}))
            }
            Err(Error::Budget { remaining, .. }) => Ok(
                json!({"status":"PROVIDER_STOP","attempt":{"kind":"REQUEST_BUDGET","remaining":remaining}}),
            ),
            Err(error) => Err(error),
        }
    }
}
