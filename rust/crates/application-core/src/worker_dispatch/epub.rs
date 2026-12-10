//! Route already-owned project tasks to accepted one-step processors.
use super::{shape::WorkerStep, strategy::Kind};
use crate::{
    session::KeyLease,
    types::{Error, Result},
};
use fuul_storage_core::queue::{Finalization, Queue};
use serde_json::Value;

mod batch;
mod chapters;
mod verify;

pub(super) async fn run(
    lease: &KeyLease<'_>,
    queue: &Queue,
    owned: &Finalization,
    kind: Kind,
    input: WorkerStep<'_>,
    observer: &mut (dyn FnMut(Value) + Send),
) -> Result<Value> {
    match kind {
        Kind::Single => chapters::single(lease, queue, owned, input, observer).await,
        Kind::Batch => batch::batch(lease, queue, owned, input, observer).await,
        Kind::Chunk => chapters::chunk(lease, queue, input, observer).await,
        Kind::Verify => verify::verify(lease, queue, owned, input, observer).await,
        _ => Err(Error::InvalidConfiguration),
    }
}
