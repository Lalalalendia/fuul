//! Original replace_batch_with_results and paid-response retention.
use super::{
    finalization::{view, Finalization},
    identity::BatchSource,
    state::Queue,
};
use crate::{epub_project::BatchPublication, Result};
use fuul_source_core::epub_batch::BatchGlossary;
mod settlement;
use rusqlite::{params, Connection};
use serde_json::{json, Value};
use std::collections::HashSet;

fn partition(
    payload: &Value,
    parent: &str,
    successful: &[(String, String)],
    failed: &[String],
) -> Result<()> {
    let chapters = payload[2].as_array().ok_or("invalid batch chapter list")?;
    let paths = chapters
        .iter()
        .map(Value::as_str)
        .collect::<Option<HashSet<_>>>()
        .ok_or("invalid batch chapter")?;
    let ids = successful
        .iter()
        .map(|(id, _)| id.as_str())
        .collect::<HashSet<_>>();
    let actual = successful
        .iter()
        .map(|(_, path)| path.as_str())
        .chain(failed.iter().map(String::as_str))
        .collect::<HashSet<_>>();
    if chapters.len() != paths.len()
        || ids.len() != successful.len()
        || ids.contains("")
        || ids.contains(parent)
        || actual.len() != successful.len() + failed.len()
        || actual != paths
    {
        return Err("batch result must partition the exact original chapter set".into());
    }
    Ok(())
}

fn commit_partition(
    tx: &Connection,
    payload: &Value,
    parent: &str,
    successful: &[(String, String)],
    failed: &[String],
) -> Result<()> {
    for (id, chapter) in successful {
        tx.execute(
            "INSERT INTO tasks(task_id,payload,status,task_type) VALUES (?,?,'completed','epub')",
            params![
                id,
                serde_json::to_string(&json!(["epub", payload[1], chapter]))?
            ],
        )?;
    }
    if failed.is_empty() {
        tx.execute("DELETE FROM tasks WHERE task_id=?", [parent])?;
    } else {
        let (kind, rest) = if failed.len() == 1 {
            ("epub", json!(failed[0]))
        } else {
            ("epub_batch", json!(failed))
        };
        tx.execute(
            "UPDATE tasks SET payload=?,task_type=? WHERE task_id=?",
            params![
                serde_json::to_string(&json!([kind, payload[1], rest]))?,
                kind,
                parent
            ],
        )?;
    }
    Ok(())
}

impl Queue {
    /// Save a usable paid response before local validation or effects.
    /// This is a private Rust checkpoint, not a legacy Python payload.
    pub fn save_batch_response(
        &self,
        expected: &Finalization,
        source: &BatchSource,
        raw: &str,
    ) -> Result<bool> {
        self.save_batch_attempt(expected, source, raw, &Value::Null)
    }

    /// Retain the original provider disposition for the later retry decision.
    pub fn save_batch_attempt(
        &self,
        expected: &Finalization,
        source: &BatchSource,
        raw: &str,
        attempt: &Value,
    ) -> Result<bool> {
        let old = expected.payload();
        if old[0] != "epub_batch"
            || !expected.debts().is_empty()
            || !(old[3].is_null() || old[3].is_object())
            || !old[3]["recovery_checkpoint"].is_null()
            || !(attempt.is_null() || attempt.is_object())
            || raw.trim().is_empty()
            || BatchSource::load(old)? != *source
        {
            return Err("invalid fresh batch response".into());
        }
        let mut payload = old.clone();
        let values = payload.as_array_mut().ok_or("invalid batch payload")?;
        values.resize_with(values.len().max(4), || Value::Null);
        if values[3].is_null() {
            values[3] = json!({});
        }
        values[3]["recovery_checkpoint"] = json!({"mode":"batch_html_v1","source_hashes":source.hashes(),"raw_response":raw,"attempt":attempt});
        self.write(|tx| {
            if view(tx, expected.parent(), &expected.worker)?.as_ref() != Some(expected) {
                return Ok(false);
            }
            if BatchSource::load(old)? != *source {
                return Err("batch source changed before commit".into());
            }
            tx.execute(
                "UPDATE tasks SET payload=? WHERE task_id=?",
                params![serde_json::to_string(&payload)?, expected.parent()],
            )?;
            Ok(true)
        })
    }

    /// Finalize the retained paid reply without a provider call. Rebuild all
    /// gates from the owned checkpoint, not caller-editable candidate JSON.
    /// The queue transaction is held across local registration. On storage
    /// failure the paid checkpoint survives; identical external writes can
    /// be replayed idempotently.
    pub fn publish_paid_batch(
        &self,
        expected: &Finalization,
        target: BatchPublication<'_>,
        context: &BatchGlossary<'_>,
    ) -> Result<Option<Value>> {
        self.write(|tx| {
            if view(tx, expected.parent(), &expected.worker)?.as_ref() != Some(expected) {
                return Ok(None);
            }
            let payload = expected.payload();
            if payload[0] != "epub_batch" || !expected.debts().is_empty() {
                return Err("invalid owned EPUB batch".into());
            }
            let source = BatchSource::load(payload)?;
            let checkpoint = &payload[3]["recovery_checkpoint"];
            if checkpoint["mode"] != "batch_html_v1"
                || checkpoint["source_hashes"] != source.hashes()
            {
                return Err("missing or stale paid batch response".into());
            }
            let raw = checkpoint["raw_response"]
                .as_str()
                .filter(|s| !s.trim().is_empty())
                .ok_or("missing paid response")?;
            let requested = target
                .completed_ids
                .iter()
                .cloned()
                .zip(source.chapters.iter().map(|(path, _)| path.clone()))
                .collect::<Vec<_>>();
            if target.completed_ids.len() != source.chapters.len() {
                return Err("invalid completed IDs scope".into());
            }
            partition(payload, expected.parent(), &requested, &[])?;
            for (id, _) in &requested {
                let exists: bool = tx.query_row(
                    "SELECT EXISTS(SELECT 1 FROM tasks WHERE task_id=?)",
                    [id],
                    |r| r.get(0),
                )?;
                if exists {
                    return Err("completed task ID already exists".into());
                }
            }
            let settled = settlement::register(&source, raw, &target, context)?;
            if BatchSource::load(payload)? != source {
                return Err("batch source changed at result commit".into());
            }
            partition(
                payload,
                expected.parent(),
                &settled.successful,
                &settled.failed,
            )?;
            commit_partition(
                tx,
                payload,
                expected.parent(),
                &settled.successful,
                &settled.failed,
            )?;
            Ok(Some(
                json!({"status":"BATCH_SETTLED","registered":settled.registered,
                "failed":settled.failures,"attempt":checkpoint["attempt"]}),
            ))
        })
    }

    /// The caller must have validated and registered each successful
    /// chapter in the project. This is only the original queue boundary.
    /// Keep the original in-progress ID and its error history for failures.
    /// IDs are supplied by the manager (no hidden random allocation).
    pub fn replace_batch_results(
        &self,
        expected: &Finalization,
        successful: &[(String, String)],
        failed: &[String],
    ) -> Result<bool> {
        let payload = expected.payload();
        if payload[0] != "epub_batch" || !expected.debts().is_empty() {
            return Err("invalid owned EPUB batch".into());
        }
        partition(payload, expected.parent(), successful, failed)?;
        let checkpoint = &payload[3]["recovery_checkpoint"];
        if !checkpoint.is_null()
            && (checkpoint["mode"] != "batch_html_v1"
                || checkpoint["source_hashes"] != BatchSource::load(payload)?.hashes())
        {
            return Err("batch checkpoint source changed".into());
        }
        self.write(|tx| {
            if view(tx, expected.parent(), &expected.worker)?.as_ref() != Some(expected) {
                return Ok(false);
            }
            if !checkpoint.is_null()
                && checkpoint["source_hashes"] != BatchSource::load(payload)?.hashes()
            {
                return Err("batch source changed at result commit".into());
            }
            commit_partition(tx, payload, expected.parent(), successful, failed)?;
            Ok(true)
        })
    }
}

#[cfg(test)]
mod tests;
