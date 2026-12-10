//! Route already-owned project tasks to accepted one-step processors.
use super::{shape::WorkerStep, strategy::Kind};
use crate::{chapter_primary::{emergency::EmergencyChapter, split::SplitChapter}, session::KeyLease, types::{Error, Result}};
use fuul_storage_core::queue::{Finalization, Queue};
use serde_json::Value;

mod batch;
mod verify;

async fn single(
    lease: &KeyLease<'_>,
    queue: &Queue,
    owned: &Finalization,
    input: WorkerStep<'_>,
    observer: &mut (dyn FnMut(Value) + Send),
) -> Result<Value> {
    let checkpoint = &owned.payload()[3]["recovery_checkpoint"];
    let split = if checkpoint["mode"] == "split_v2" {
        Some(input.split.unwrap_or((1, "resume")))
    } else if checkpoint.is_null() {
        input.split
    } else {
        None
    };
    if let Some((soft_target, log_prefix)) = split {
        lease
            .process_split_chapter(
                queue,
                SplitChapter {
                    primary: input.primary,
                    soft_target,
                    log_prefix,
                },
                observer,
            )
            .await
    } else {
        lease
            .process_primary_chapter(queue, input.primary, observer)
            .await
    }
}

pub(super) async fn run(
    lease: &KeyLease<'_>,
    queue: &Queue,
    owned: &Finalization,
    kind: Kind,
    input: WorkerStep<'_>,
    observer: &mut (dyn FnMut(Value) + Send),
) -> Result<Value> {
    match kind {
        Kind::Single => single(lease, queue, owned, input, observer).await,
        Kind::Batch => batch::batch(lease, queue, owned, input, observer).await,
        Kind::Chunk => {
            let p = &input.primary.publication;
            lease
                .process_emergency_chapter(
                    queue,
                    EmergencyChapter {
                        task_id: p.local.parent,
                        worker: p.local.worker,
                        request: input.primary.request,
                        custom_prompt: input.primary.custom_prompt,
                        glossary_context: input.primary.glossary_context,
                        glossary: p.local.glossary,
                        now: p.now,
                    },
                    observer,
                )
                .await
        }
        Kind::Verify => verify::verify(lease, queue, owned, input, observer).await,
        _ => Err(Error::InvalidConfiguration),
    }
}
