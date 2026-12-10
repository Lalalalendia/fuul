//! Admitted two-phase glossary requests; retain the paid reply for local commit.
mod checkpoint;
mod contract;
mod prepare;
mod report;

pub use contract::{CanonizationContext, GlossaryRequest};
pub use report::GlossaryReport;

use crate::{
    session::KeyLease,
    types::{Error, Execution, Request, Result},
};
use fuul_storage_core::queue::Queue;
use serde_json::Value;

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
