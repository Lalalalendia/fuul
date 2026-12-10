//! Admitted chapter-context worker, including cache-only settlement.
mod outcome;
use crate::{
    session::KeyLease,
    types::{Error, Execution, Request, Result},
};
use fuul_storage_core::queue::{
    context_tasks::{ContextBatch, ContextRules},
    Finalization, Queue,
};
use serde_json::{json, Value};

pub struct ContextRequest<'a> {
    pub task: &'a str,
    pub worker: &'a str,
    pub request: Request<'a>,
    pub rules: ContextRules<'a>,
    pub allow_provider: bool,
    pub now: f64,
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
    pub async fn process_context_task(
        &self,
        queue: &Queue,
        input: ContextRequest<'_>,
        observer: &mut (dyn FnMut(Value) + Send),
    ) -> Result<Value> {
        run(self, queue, input, &mut Live(observer)).await
    }
}

async fn run(
    lease: &KeyLease<'_>,
    queue: &Queue,
    input: ContextRequest<'_>,
    sender: &mut impl Sender,
) -> Result<Value> {
    input.request.allowed()?;
    let Some(owned) = queue
        .finalization_view(input.task, input.worker)
        .map_err(|_| Error::Storage)?
    else {
        return Ok(json!({"status":"STALE_OWNER"}));
    };
    let batch = ContextBatch::capture(&owned, input.rules).map_err(|_| Error::Storage)?;
    if owned.context_checkpoint().is_some() {
        return local(queue, &owned, &batch, input.now);
    }
    let pending = batch.pending().map_err(|_| Error::Storage)?;
    if pending.is_empty() {
        return local(queue, &owned, &batch, input.now);
    }
    if !input.allow_provider {
        return Ok(json!({"status":"LOCAL_ONLY_BLOCKED"}));
    }
    let mut settings = input.request.settings.clone();
    if !settings.is_object() {
        return Err(Error::InvalidConfiguration);
    }
    settings["prompt"] = json!(batch
        .prompt(&pending)
        .map_err(|_| Error::InvalidConfiguration)?);
    settings["system_instruction"] = Value::Null;
    settings["allow_incomplete"] = json!(false);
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
                role: "semantic_preflight",
                settings: &settings,
                ..input.request
            },
        )
        .await?;
    if execution.attempt.outcome["kind"] == "CANCEL" {
        return Err(Error::Cancelled);
    }
    let (raw, partial, status, attempt) = outcome::reply(&execution);
    let Some(raw) = raw else {
        return Ok(json!({"status":status,"attempt":attempt}));
    };
    let Some(retained) = queue
        .stage_context_reply(&owned, &batch, &pending, raw, partial)
        .map_err(|_| Error::Storage)?
    else {
        return Ok(json!({"status":"STALE_OWNER"}));
    };
    let mut report = local(queue, &retained, &batch, input.now)?;
    report["attempt"] = attempt;
    Ok(report)
}

fn local(queue: &Queue, owned: &Finalization, batch: &ContextBatch<'_>, now: f64) -> Result<Value> {
    Ok(queue
        .settle_context_batch(owned, batch, now)
        .map_err(|_| Error::Storage)?
        .unwrap_or_else(|| json!({"status":"STALE_OWNER"})))
}

#[cfg(test)]
mod tests;
