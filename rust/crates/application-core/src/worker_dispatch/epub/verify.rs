use super::super::shape::WorkerStep;
use crate::{
    session::KeyLease,
    targeted_repair::continuation::RepairTask,
    types::{Error, Result},
};
use fuul_storage_core::{
    epub_project::repair::RepairPublication,
    queue::{Finalization, Queue},
};
use serde_json::Value;

pub(super) async fn verify(
    lease: &KeyLease<'_>,
    queue: &Queue,
    owned: &Finalization,
    input: WorkerStep<'_>,
    observer: &mut (dyn FnMut(Value) + Send),
) -> Result<Value> {
    let candidate = owned.payload()[1]
        .as_i64()
        .filter(|v| *v > 0)
        .ok_or(Error::InvalidConfiguration)?;
    let p = &input.primary.publication;
    lease
        .process_repair_task(
            queue,
            RepairTask {
                task_id: p.local.parent,
                worker: p.local.worker,
                request: input.primary.request,
                target: RepairPublication {
                    project: p.project,
                    output_directory: p.output_directory,
                    epub: input.epub,
                    candidate_id: candidate,
                    now: p.now,
                },
            },
            input.context,
            observer,
        )
        .await
}
