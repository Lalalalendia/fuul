//! Direct text uses the original alternating stream strategy.
use super::config::RawDriver;
use crate::{
    raw_text_worker::RawTextRequest,
    session_runtime::worker::WorkerContext,
    types::{Error, Result},
    worker_dispatch,
};
use serde_json::{json, Value};

impl RawDriver {
    pub(super) async fn task(&self, ctx: &WorkerContext<'_>, task: &str) -> Result<Value> {
        let history = ctx.queue.history(task).map_err(|_| Error::Storage)?;
        let attempts = history["total_count"].as_u64().ok_or(Error::Storage)?;
        let mut settings = self.settings.request.clone();
        settings["stream"] =
            worker_dispatch::strategy("raw_text_translation", attempts)?["stream"].clone();
        let input = RawTextRequest {
            task,
            worker: ctx.worker_id,
            request: self.request(ctx, &settings),
            prompt: &self.settings.prompt,
            allow_provider: self.settings.allow_provider,
        };
        match ctx
            .lease
            .process_raw_text_task(ctx.queue, input, &mut |_| {})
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
