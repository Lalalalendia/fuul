//! Persist paid primary coverage before rendering, debt planning or file
//! writes. A restart can finish locally without another Gemini request.
use super::{
    debt::insert_debt,
    debt_scope,
    finalization::{view, Finalization},
    state::Queue,
};
use crate::Result;
use rusqlite::params;
use serde_json::{json, Value};

fn checkpoint(payload: &Value, recovery: &Value, pending: bool, complete: bool) -> Result<Value> {
    let mut data = debt_scope::checkpoint(payload, recovery)?;
    let checkpoint = &mut data[3]["recovery_checkpoint"];
    checkpoint["deferred_recovery"] = json!(!pending);
    checkpoint["finalize_only"] = json!(!pending);
    checkpoint["_fuul_primary_pending"] = json!(pending);
    checkpoint["_fuul_primary_complete"] = json!(complete);
    Ok(data)
}

fn valid(recovery: &Value) -> bool {
    recovery["mode"] == "coverage_v2"
        && recovery["source_hash"]
            .as_str()
            .is_some_and(|s| s.len() == 64)
        && recovery["coverage"]["job_id"]
            .as_str()
            .is_some_and(|s| !s.is_empty())
        && recovery["coverage"]["atom_scope"]
            .as_array()
            .is_some_and(|v| !v.is_empty())
        && recovery["coverage"]["segments"].is_array()
}

impl Queue {
    pub fn save_primary_response(&self, expected: &Finalization, recovery: &Value) -> Result<bool> {
        let old = expected.payload();
        if old[0] != "epub"
            || !expected.debts().is_empty()
            || !old[3]["recovery_checkpoint"].is_null()
            || !old[3]["partial_translation"].is_null()
            || !valid(recovery)
        {
            return Err("invalid fresh primary checkpoint".into());
        }
        let payload = checkpoint(old, recovery, true, false)?;
        self.write(|tx| {
            if view(tx, expected.parent(), &expected.worker)?.as_ref() != Some(expected) {
                return Ok(false);
            }
            Ok(tx.execute(
                "UPDATE tasks SET payload=? WHERE task_id=?",
                params![serde_json::to_string(&payload)?, expected.parent()],
            )? == 1)
        })
    }

    /// Convert a stored primary response into either held debt jobs or a
    /// local-only completion. A failed plan leaves the response intact.
    pub fn stage_primary_plan(
        &self,
        expected: &Finalization,
        jobs: &[Value],
        now: f64,
    ) -> Result<bool> {
        let old = expected.payload();
        let recovery = &old[3]["recovery_checkpoint"];
        if !now.is_finite()
            || old[0] != "epub"
            || !expected.debts().is_empty()
            || recovery["_fuul_primary_pending"] != true
            || !valid(recovery)
        {
            return Err("invalid pending primary checkpoint".into());
        }
        let complete = jobs.is_empty();
        if complete
            && (!recovery["coverage"]["missing_atom_ids"]
                .as_array()
                .is_some_and(Vec::is_empty)
                || recovery["coverage"]["segments"]
                    .as_array()
                    .is_none_or(Vec::is_empty))
        {
            return Err("incomplete primary checkpoint cannot be finalized".into());
        }
        let payload = checkpoint(old, recovery, false, complete)?;
        self.write(|tx| {
            if view(tx, expected.parent(), &expected.worker)?.as_ref() != Some(expected) {
                return Ok(false);
            }
            if complete {
                tx.execute(
                    "UPDATE tasks SET payload=? WHERE task_id=?",
                    params![serde_json::to_string(&payload)?, expected.parent()],
                )?;
            } else {
                tx.execute(
                    "UPDATE tasks SET payload=?,status='held',worker_id=NULL WHERE task_id=?",
                    params![serde_json::to_string(&payload)?, expected.parent()],
                )?;
                for job in jobs {
                    insert_debt(tx, expected.parent(), job, now)?;
                }
            }
            Ok(true)
        })
    }
}
