//! Original local recovery continuation: refuse repeated failed
//! completeness scope, otherwise defer another owned repair round.
use crate::types::{Error, Result};
use fuul_source_core::primary_debts;
use fuul_storage_core::queue::{Finalization, Queue};
use serde_json::{json, Value};

pub(crate) fn replan(
    queue: &Queue,
    view: &Finalization,
    result: &Value,
    now: f64,
) -> Result<Value> {
    let chapter = view.payload()[2]
        .as_str()
        .ok_or(Error::InvalidConfiguration)?;
    let namespace = format!("{}\0round:{}", view.parent(), view.debts().len());
    let jobs = match primary_debts::materialize(&namespace, chapter, result) {
        Ok(jobs) if !jobs.is_empty() => jobs,
        _ => return Ok(json!({"status":"NEEDS_RECOVERY_PLANNER"})),
    };
    let repeated = jobs.iter().any(|job| {
        job["debt_kind"] == "completeness"
            && view.debts().iter().any(|old| {
                old["kind"] == "completeness"
                    && old["payload"]["atom_ids"] == job["payload"]["atom_ids"]
            })
    });
    if repeated {
        return Ok(json!({"status":"RECOVERY_EXHAUSTED","reason":"repeated_completeness_scope"}));
    }
    let old = &view.payload()[3]["recovery_checkpoint"]["coverage"];
    if old["segments"] == result["checkpoint"]["segments"] {
        return Ok(json!({"status":"RECOVERY_EXHAUSTED","reason":"unchanged_coverage"}));
    }
    if !queue
        .stage_residual_plan(view, &result["checkpoint"], &jobs, now)
        .map_err(|_| Error::Storage)?
    {
        return Ok(json!({"status":"STALE_OWNER"}));
    }
    Ok(json!({"status":"DEFERRED","debt_count":jobs.len(),"residual":true}))
}
