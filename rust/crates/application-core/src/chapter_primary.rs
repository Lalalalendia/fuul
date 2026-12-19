//! Owned single-EPUB primary request through the admitted Gemini executor.
//! No hidden provider retries. The manager consumes stop/unsupported states.
use crate::{
    chapter_publish::PublishChapter,
    session::KeyLease,
    types::{Error, Execution, Request, Result},
};
use fuul_storage_core::queue::Queue;
use serde_json::{json, Value};
use std::path::Path;

mod attempt;
pub(crate) mod batch;
pub(crate) mod emergency;
mod fixture_replay;
mod response;
mod scope;
pub(crate) mod split;
mod wire;

pub struct PrimaryChapter<'a> {
    pub publication: PublishChapter<'a>,
    pub request: Request<'a>,
    pub job: &'a str,
    pub custom_prompt: &'a str,
    pub glossary_context: &'a str,
}

pub struct BatchChapter<'a> {
    pub task_id: &'a str,
    pub worker: &'a str,
    pub request: Request<'a>,
    pub custom_prompt: &'a str,
    pub glossary_context: &'a str,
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
    pub async fn process_primary_chapter(
        &self,
        queue: &Queue,
        input: PrimaryChapter<'_>,
        observer: &mut (dyn FnMut(Value) + Send),
    ) -> Result<Value> {
        run(self, queue, input, &mut Live(observer)).await
    }

    /// Keep a durable, separate accepted-coverage checkpoint before local
    /// finalization. A checkpoint failure never authorizes a second send.
    pub(crate) async fn process_primary_chapter_checkpointed(
        &self,
        queue: &Queue,
        input: PrimaryChapter<'_>,
        checkpoint: &Path,
        observer: &mut (dyn FnMut(Value) + Send),
    ) -> Result<Value> {
        run_checkpointed(self, queue, input, &mut Live(observer), Some(checkpoint)).await
    }
}

async fn run(
    lease: &KeyLease<'_>,
    queue: &Queue,
    input: PrimaryChapter<'_>,
    sender: &mut impl Sender,
) -> Result<Value> {
    run_checkpointed(lease, queue, input, sender, None).await
}

async fn run_checkpointed(
    lease: &KeyLease<'_>,
    queue: &Queue,
    input: PrimaryChapter<'_>,
    sender: &mut impl Sender,
    checkpoint: Option<&Path>,
) -> Result<Value> {
    if input.request.cancel.is_cancelled() {
        return Err(Error::Cancelled);
    }
    let Some(owned) = scope::Owned::load(queue, &input.publication)? else {
        return Ok(json!({"status":"STALE_OWNER"}));
    };
    if owned.saved() {
        return response::resume(queue, input.publication, owned);
    }
    response::check_checkpoint_target(checkpoint)?;
    input.request.allowed()?;
    if input.job.is_empty() || !input.request.settings.is_object() {
        return Err(Error::InvalidConfiguration);
    }
    let prepared = owned.prepare(&input.publication, input.job)?;
    if prepared["atoms"].as_array().is_none_or(Vec::is_empty) {
        return Ok(json!({"status":"UNSUPPORTED_EMPTY_SOURCE"}));
    }
    let settings = wire::settings(
        input.request.settings,
        &prepared,
        input.job,
        input.custom_prompt,
        input.glossary_context,
    )?;
    let request = Request {
        settings: &settings,
        role: "translation",
        ..input.request
    };
    let execution = sender.send(lease, request).await?;
    let outcome = response::save(queue, &owned, &prepared, &execution, checkpoint)?;
    if outcome["status"] != "PRIMARY_SAVED" {
        return Ok(outcome);
    }
    let Some(owned) = scope::Owned::load(queue, &input.publication)? else {
        return Ok(json!({"status":"STALE_OWNER","attempt":outcome["attempt"]}));
    };
    let mut result = response::resume(queue, input.publication, owned)?;
    result["attempt"] = outcome["attempt"].clone();
    Ok(result)
}

pub(crate) use response::review_primary_coverage;

#[cfg(test)]
mod tests;
