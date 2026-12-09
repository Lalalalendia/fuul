//! Compare-and-swap split checkpoint with optional atomic debt handoff.
use super::{
    debt::insert_debt,
    debt_scope,
    finalization::{view, Finalization},
    state::Queue,
};
use crate::Result;
use rusqlite::params;
use serde_json::{json, Value};

fn valid(old: &Value, next: &Value) -> bool {
    next["mode"] == "split_v2"
        && next["schema_version"] == 2
        && next["tree"].is_object()
        && next["source_hash"].as_str().is_some_and(|s| s.len() == 64)
        && next["_fuul_document"]
            .as_str()
            .is_some_and(|s| !s.is_empty())
        && (old.is_null()
            || [
                "mode",
                "schema_version",
                "source_hash",
                "_fuul_source_hash",
                "_fuul_document",
                "_fuul_chapter",
                "_fuul_soft_target",
            ]
            .iter()
            .all(|key| old[*key] == next[*key]))
}

fn deferred(node: &Value, job: &Value) -> bool {
    match node["kind"].as_str() {
        Some("branch") => deferred(&node["left"], job) || deferred(&node["right"], job),
        Some("deferred_leaf") => node["job_id"] == *job,
        _ => false,
    }
}

impl Queue {
    pub fn stage_split(
        &self,
        expected: &Finalization,
        recovery: &Value,
        jobs: &[Value],
        now: f64,
    ) -> Result<bool> {
        let old = expected.payload();
        if old[0] != "epub"
            || !old[3]["partial_translation"].is_null()
            || !now.is_finite()
            || !valid(&old[3]["recovery_checkpoint"], recovery)
            || recovery["_fuul_chapter"] != old[2]
            || expected
                .debts()
                .iter()
                .any(|debt| debt["status"] != "completed")
        {
            return Err("invalid split checkpoint transition".into());
        }
        if jobs.iter().any(|job| {
            job["chapter_path"] != old[2] || !deferred(&recovery["tree"], &job["job_id"])
        }) {
            return Err("split debt outside deferred leaf scope".into());
        }
        let mut payload = debt_scope::checkpoint(old, recovery)?;
        payload[3]["recovery_checkpoint"]["deferred_recovery"] = json!(!jobs.is_empty());
        payload[3]["recovery_checkpoint"]["finalize_only"] = json!(!jobs.is_empty());
        self.write(|tx| {
            if view(tx, expected.parent(), &expected.worker)?.as_ref() != Some(expected) {
                return Ok(false);
            }
            if jobs.is_empty() {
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
