//! Admitted direct-text processor. No EPUB publication or hidden retry.
mod outcome;
mod prompt;

use crate::{
    session::KeyLease,
    types::{Error, Execution, Request, Result},
};
use fuul_storage_core::queue::Queue;
pub use prompt::RawPromptSettings;
use serde_json::{json, Value};

pub struct RawTextRequest<'a> {
    pub task: &'a str,
    pub worker: &'a str,
    pub request: Request<'a>,
    pub prompt: &'a RawPromptSettings,
    pub allow_provider: bool,
}

trait Sender {
    async fn send(&mut self, lease: &KeyLease<'_>, request: Request<'_>) -> Result<Execution>;
}

struct Live<'a>(&'a mut (dyn FnMut(Value) + Send));

impl Sender for Live<'_> {
    async fn send(&mut self, lease: &KeyLease<'_>, request: Request<'_>) -> Result<Execution> {
        lease.execute(request, self.0).await
    }
}

impl KeyLease<'_> {
    pub async fn process_raw_text_task(
        &self,
        queue: &Queue,
        input: RawTextRequest<'_>,
        observer: &mut (dyn FnMut(Value) + Send),
    ) -> Result<Value> {
        run(self, queue, input, &mut Live(observer)).await
    }
}

async fn run(
    lease: &KeyLease<'_>,
    queue: &Queue,
    input: RawTextRequest<'_>,
    sender: &mut impl Sender,
) -> Result<Value> {
    input.request.allowed()?;
    let Some(owned) = queue
        .finalization_view(input.task, input.worker)
        .map_err(|_| Error::Storage)?
    else {
        return Ok(json!({"status":"STALE_OWNER"}));
    };
    if !owned.debts().is_empty() {
        return Err(Error::InvalidConfiguration);
    }
    let settings = input
        .prompt
        .prepare(owned.payload(), input.request.settings)?;
    if !input.allow_provider {
        return Ok(json!({"status":"LOCAL_ONLY_BLOCKED"}));
    }
    if queue
        .finalization_view(input.task, input.worker)
        .map_err(|_| Error::Storage)?
        .as_ref()
        != Some(&owned)
    {
        return Ok(json!({"status":"STALE_OWNER"}));
    }
    let execution = sender
        .send(
            lease,
            Request {
                settings: &settings,
                role: "translation",
                ..input.request
            },
        )
        .await?;
    if execution.attempt.outcome["kind"] == "CANCEL" {
        return Err(Error::Cancelled);
    }
    let reply = outcome::reply(&execution);
    let Some(html) = reply.html else {
        return Ok(json!({"status":reply.status,"attempt":reply.attempt}));
    };
    if !queue
        .settle_raw_text(&owned, &html, reply.partial)
        .map_err(|_| Error::Storage)?
    {
        return Ok(json!({"status":"STALE_OWNER"}));
    }
    Ok(json!({"status":"RAW_TEXT_SETTLED","partial":reply.partial,"attempt":reply.attempt}))
}

#[cfg(test)]
mod tests;
