//! Bind an accepted provider reply to the exact task; snapshots preserve it.
use super::super::{
    finalization::{view, Finalization},
    state::Queue,
};
use super::ownership::owned;
use crate::Result;
use fuul_source_core::chapter_context::sha;
use rusqlite::params;
use serde_json::{json, Value};

const KEY: &str = "_fuul_glossary_reply_v1";

fn scope(payload: &Value) -> Result<String> {
    let mut original = payload.clone();
    original[3]
        .as_object_mut()
        .ok_or("missing glossary phase metadata")?
        .remove(KEY);
    Ok(sha(&original.to_string()))
}

impl Finalization {
    /// Corrupt retained replies are local blockers, never a new paid request.
    pub fn glossary_checkpoint(&self) -> Result<Option<&Value>> {
        let Some(checkpoint) = self.payload()[3].get(KEY) else {
            return Ok(None);
        };
        if self.payload()[0] != "glossary_batch_task"
            || checkpoint["task_hash"] != scope(self.payload())?
            || checkpoint["phase"] != self.payload()[3]["phase"]
            || !checkpoint["raw"].is_string()
            || !checkpoint["partial"].is_boolean()
        {
            return Err("invalid retained glossary reply".into());
        }
        Ok(Some(checkpoint))
    }
}

impl Queue {
    /// No replacement of an existing paid checkpoint. A stale owner cannot
    /// modify a task now held by another worker.
    pub fn stage_glossary_reply(
        &self,
        expected: &Finalization,
        reply: &Value,
    ) -> Result<Option<Finalization>> {
        let phase = reply["phase"].as_str().ok_or("missing glossary phase")?;
        if !matches!(phase, "discovery" | "canonization")
            || !reply["raw"].is_string()
            || !reply["partial"].is_boolean()
        {
            return Err("invalid glossary reply checkpoint".into());
        }
        self.write(|tx| {
            if !owned(tx, expected, phase)? {
                return Ok(None);
            }
            if expected.glossary_checkpoint()?.is_some() {
                return Err("glossary reply already retained".into());
            }
            let mut payload = expected.payload().clone();
            let mut checkpoint = reply.clone();
            checkpoint["task_hash"] = json!(scope(&payload)?);
            payload[3][KEY] = checkpoint;
            if tx.execute(
                "UPDATE tasks SET payload=? WHERE task_id=? AND worker_id=? AND status='in_progress'",
                params![payload.to_string(), expected.parent(), expected.worker],
            )? != 1 {
                return Err("glossary checkpoint ownership lost".into());
            }
            view(tx, expected.parent(), &expected.worker)
        })
    }
}
