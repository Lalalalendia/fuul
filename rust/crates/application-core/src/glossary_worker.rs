//! Admitted two-phase glossary requests; retain the paid reply for local commit.
mod prepare;
mod report;

pub use prepare::CanonizationContext;
pub use report::GlossaryReport;

use crate::{
    session::KeyLease,
    types::{Error, Execution, Request, Result},
};
use fuul_storage_core::queue::Queue;
use serde_json::Value;

pub struct GlossaryRequest<'a> {
    pub task: &'a str,
    pub worker: &'a str,
    pub request: Request<'a>,
    pub prompt_settings: &'a Value,
    pub use_system_instruction: bool,
    pub force_accept: bool,
    pub canonization_batch_size: i64,
    /// The original filter/formatter is a caller-owned boundary, not a
    /// substitute exact-only matcher. Required for nonempty canonization.
    pub canonization_context: Option<CanonizationContext<'a>>,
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
    pub async fn request_glossary(
        &self,
        queue: &Queue,
        input: GlossaryRequest<'_>,
        observer: &mut (dyn FnMut(Value) + Send),
    ) -> Result<Option<GlossaryReport>> {
        run(self, queue, input, &mut Live(observer)).await
    }
}

async fn run(
    lease: &KeyLease<'_>,
    queue: &Queue,
    input: GlossaryRequest<'_>,
    sender: &mut impl Sender,
) -> Result<Option<GlossaryReport>> {
    input.request.allowed()?;
    let Some(owned) = queue
        .finalization_view(input.task, input.worker)
        .map_err(|_| Error::Storage)?
    else {
        return Ok(None);
    };
    let prepared = prepare::build(queue, &owned, &input)?;
    if queue
        .finalization_view(input.task, input.worker)
        .map_err(|_| Error::Storage)?
        .as_ref()
        != Some(&owned)
    {
        return Ok(None);
    }
    let Some(settings) = prepared.settings else {
        return Ok(Some(GlossaryReport::empty(owned, prepared.phase)));
    };
    input.request.allowed()?;
    let execution = sender
        .send(
            lease,
            Request {
                role: "glossary",
                settings: &settings,
                ..input.request
            },
        )
        .await?;
    if execution.attempt.outcome["kind"] == "CANCEL" {
        return Err(Error::Cancelled);
    }
    Ok(Some(GlossaryReport::received(
        owned,
        prepared.phase,
        execution,
    )))
}

#[cfg(test)]
mod tests;
