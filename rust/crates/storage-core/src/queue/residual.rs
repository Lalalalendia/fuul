//! Apply an owned, completed repair round and defer remaining exact debts
//! in a single queue transaction. Retain all original debt history.
use super::{
    debt::insert_debt,
    debt_scope,
    finalization::{view, Finalization},
    state::Queue,
};
use crate::Result;
use rusqlite::params;
use serde_json::{json, Value};

fn next_checkpoint(expected: &Finalization, coverage: &Value) -> Result<Value> {
    let payload = expected.payload();
    let old = &payload[3]["recovery_checkpoint"];
    let before = &old["coverage"];
    if payload[0] != "epub"
        || old["mode"] != "coverage_v2"
        || old["deferred_recovery"] != true
        || old["finalize_only"] != true
        || expected.debts().is_empty()
        || expected
            .debts()
            .iter()
            .any(|debt| debt["status"] != "completed")
        || coverage["job_id"] != before["job_id"]
        || coverage["atom_scope"] != before["atom_scope"]
        || coverage["scope_hash"] != before["scope_hash"]
        || !coverage["segments"].is_array()
    {
        return Err("invalid residual recovery scope".into());
    }
    let mut recovery = old.clone();
    recovery["coverage"] = coverage.clone();
    recovery["_fuul_applied_debts"] = json!(expected
        .debts()
        .iter()
        .map(|debt| debt["debt_id"].clone())
        .collect::<Vec<_>>());
    recovery["_fuul_primary_pending"] = json!(false);
    recovery["_fuul_primary_complete"] = json!(false);
    debt_scope::checkpoint(payload, &recovery)
}

impl Queue {
    pub fn stage_residual_plan(
        &self,
        expected: &Finalization,
        coverage: &Value,
        jobs: &[Value],
        now: f64,
    ) -> Result<bool> {
        if jobs.is_empty() || !now.is_finite() {
            return Err("invalid residual repair jobs".into());
        }
        let payload = next_checkpoint(expected, coverage)?;
        self.write(|tx| {
            if view(tx, expected.parent(), &expected.worker)?.as_ref() != Some(expected) {
                return Ok(false);
            }
            tx.execute(
                "UPDATE tasks SET payload=?,status='held',worker_id=NULL WHERE task_id=?",
                params![serde_json::to_string(&payload)?, expected.parent()],
            )?;
            for job in jobs {
                if job["job_id"] != coverage["job_id"]
                    || job["chapter_path"] != expected.payload()[2]
                {
                    return Err("residual job outside owned chapter".into());
                }
                insert_debt(tx, expected.parent(), job, now)?;
            }
            Ok(true)
        })
    }
}
