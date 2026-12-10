//! One owned repair_verify_task from the original Python task factory.
use crate::{
    session::KeyLease,
    types::{Error, Request, Result},
};
use fuul_source_core::epub_batch::BatchGlossary;
use fuul_storage_core::{
    epub_project::repair::RepairPublication,
    quality_store::QualityStore,
    queue::{Finalization, Queue},
};
use serde_json::{json, Value};

pub struct RepairTask<'a> {
    pub task_id: &'a str,
    pub worker: &'a str,
    pub target: RepairPublication<'a>,
    pub request: Request<'a>,
}

fn owned(queue: &Queue, input: &RepairTask<'_>) -> Result<Option<Finalization>> {
    let view = queue
        .finalization_view(input.task_id, input.worker)
        .map_err(|_| Error::Storage)?;
    if let Some(view) = &view {
        if view.payload() != &json!(["repair_verify_task", input.target.candidate_id])
            || !view.debts().is_empty()
        {
            return Err(Error::InvalidConfiguration);
        }
    }
    Ok(view)
}

fn local(
    queue: &Queue,
    expected: &Finalization,
    target: RepairPublication<'_>,
    context: &BatchGlossary<'_>,
) -> Result<Value> {
    Ok(queue
        .publish_owned_repair(expected, target, context)
        .map_err(|_| Error::Storage)?
        .unwrap_or_else(|| json!({"status":"STALE_OWNER"})))
}

impl KeyLease<'_> {
    /// Execute at most one verifier request. No generation or translation.
    /// The manager owns retry pacing, quota/drain handling and snapshot I/O.
    pub async fn process_repair_task(
        &self,
        queue: &Queue,
        input: RepairTask<'_>,
        context: &BatchGlossary<'_>,
        observer: &mut (dyn FnMut(Value) + Send),
    ) -> Result<Value> {
        let Some(expected) = owned(queue, &input)? else {
            return Ok(json!({"status":"STALE_OWNER"}));
        };
        let store = QualityStore::open(input.target.project).map_err(|_| Error::Storage)?;
        let candidate = store
            .repair_candidate(input.target.candidate_id)
            .map_err(|_| Error::Storage)?
            .ok_or(Error::InvalidConfiguration)?;
        match candidate["verification_status"].as_str() {
            Some("accepted") => return local(queue, &expected, input.target, context),
            Some("rejected" | "review_required") => {
                return Ok(queue
                    .complete_terminal_repair(&expected, input.target.project)
                    .map_err(|_| Error::Storage)?
                    .unwrap_or_else(|| json!({"status":"STALE_OWNER"})));
            }
            Some("pending") => {}
            _ => return Err(Error::InvalidConfiguration),
        }
        let verification = store
            .prepare_repair_verification(input.target.candidate_id)
            .map_err(|_| Error::Storage)?
            .ok_or(Error::InvalidConfiguration)?;
        drop(store);
        if verification.verified().is_some() {
            return local(queue, &expected, input.target, context);
        }
        if queue
            .finalization_view(input.task_id, input.worker)
            .map_err(|_| Error::Storage)?
            .as_ref()
            != Some(&expected)
        {
            return Ok(json!({"status":"STALE_OWNER"}));
        }
        let report = self
            .verify_targeted_repair(verification, input.request, observer)
            .await?;
        let result =
            report.persist_owned(queue, &expected, input.target.project, input.target.now)?;
        if result["status"] == "AWAITING_PROMOTION" {
            return local(queue, &expected, input.target, context);
        }
        Ok(result)
    }
}
