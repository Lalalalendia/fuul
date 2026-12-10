//! Adapt one processor disposition to the original policy and queue effects.
use crate::{
    session::KeyLease,
    types::{Error, Result},
    worker_policy,
};
use fuul_storage_core::queue::{
    tasks::{FailureAction, FailureClaim},
    Queue,
};
use serde_json::{json, Value};

#[derive(Clone, Copy)]
pub struct FailureSettings<'a> {
    pub chunk_on_error: bool,
    /// Runway checked by the manager against the actual admitted key/model.
    pub fresh_budget_ok: bool,
    pub network_warnings: i64,
    pub emergency_ids: &'a [String],
    pub now: f64,
}

fn action<'a>(decision: &Value, options: FailureSettings<'a>) -> Result<FailureAction<'a>> {
    if decision["exhausted"] == true {
        return Ok(FailureAction::StopWorker);
    }
    match decision["action"].as_str() {
        Some("RETRY_COUNTABLE") => Ok(FailureAction::RetryCountable),
        Some("RETRY_NON_COUNTABLE") => Ok(FailureAction::RetryNonCountable),
        Some("FAIL_PERMANENTLY") => Ok(FailureAction::Fail),
        Some("ABORT_WORKER") => Ok(FailureAction::StopWorker),
        Some("RETRY_FRESH_ONCE") => Ok(FailureAction::Fresh {
            budget_ok: options.fresh_budget_ok,
            reason: "terminal_targeted_recovery",
        }),
        Some("FAIL_AND_ATTEMPT_CHUNK") => Ok(FailureAction::Emergency {
            ids: options.emergency_ids,
        }),
        _ => Err(Error::InvalidConfiguration),
    }
}

fn checkpoint(payload: &Value) -> &Value {
    match payload[0].as_str() {
        Some("epub" | "epub_batch") => &payload[3]["recovery_checkpoint"],
        Some("epub_chunk") => &payload[8]["recovery_checkpoint"],
        _ => &Value::Null,
    }
}

impl KeyLease<'_> {
    /// Apply one original failure decision. Local I/O/configuration errors
    /// must not be classified as paid provider failures.
    pub fn commit_worker_failure(
        &self,
        queue: &Queue,
        claim: &FailureClaim,
        model: &str,
        error: &Value,
        options: FailureSettings<'_>,
    ) -> Result<Value> {
        self.session.model(model)?;
        if error["recovery_checkpoint"].is_object()
            && &error["recovery_checkpoint"] != checkpoint(claim.payload())
        {
            return Err(Error::InvalidConfiguration);
        }
        let input = json!({"payload":claim.payload(),"history":claim.history(),"error":error,
            "chunk_on_error":options.chunk_on_error,"fresh_budget_ok":options.fresh_budget_ok,
            "network_warnings":options.network_warnings});
        let decision = worker_policy::decide(&input);
        let transition = action(&decision, options)?;
        let recorded = decision["recorded"].as_str();
        let Some(queue_result) = queue
            .settle_worker_failure(claim, transition, recorded, options.now)
            .map_err(|_| Error::Storage)?
        else {
            return Ok(json!({"status":"STALE_OWNER"}));
        };
        // Apply model/key effects only after the queue CAS. If effects fail,
        // the manager must stop, not replay the counted decision.
        let effects = self.apply_worker_effects(model, &input, decision)?;
        Ok(json!({"status":queue_result["status"],"queue":queue_result,"decision":effects}))
    }
}

fn network_partial(attempt: &Value) -> bool {
    attempt["kind"] == "PARTIAL_GENERATION"
        && (attempt["network_partial"] == true
            || matches!(
                attempt["reason"].as_str(),
                Some(
                    "NETWORK_ERROR"
                        | "TRANSPORT_STALLED"
                        | "TRANSPORT_TRUNCATED"
                        | "STREAM_TRUNCATED"
                        | "CONNECTION_RESET"
                )
            ))
}

pub(super) fn processor_error(result: &Value) -> Option<Value> {
    let attempt = &result["attempt"];
    match result["status"].as_str()? {
        "PROVIDER_STOP" => Some(attempt.clone()),
        "BATCH_SETTLED"
            if result["failed"]
                .as_array()
                .is_some_and(|rows| !rows.is_empty()) =>
        {
            if network_partial(attempt)
                || (attempt["status"] == "error" && attempt["kind"] != "PARTIAL_GENERATION")
            {
                Some(attempt.clone())
            } else {
                Some(json!({"kind":"VALIDATION"}))
            }
        }
        _ => None,
    }
}
