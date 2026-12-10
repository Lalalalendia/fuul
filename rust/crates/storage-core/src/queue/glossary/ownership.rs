//! Shared ownership and completion guards for both glossary phases.
use super::super::finalization::{view, Finalization};
use crate::Result;
use rusqlite::{params, Connection};

pub(super) fn owned(conn: &Connection, expected: &Finalization, phase: &str) -> Result<bool> {
    if view(conn, expected.parent(), &expected.worker)?.as_ref() != Some(expected) {
        return Ok(false);
    }
    if expected.payload()[0] != "glossary_batch_task"
        || expected.payload()[3]["phase"] != phase
        || !expected.debts().is_empty()
    {
        return Err("invalid owned glossary task scope".into());
    }
    Ok(true)
}

pub(super) fn complete(conn: &Connection, expected: &Finalization) -> Result<()> {
    let mut payload = expected.payload().clone();
    payload[3]
        .as_object_mut()
        .ok_or("missing glossary phase metadata")?
        .remove("_fuul_glossary_reply_v1");
    if conn.execute(
        "UPDATE tasks SET status='completed',payload=? WHERE task_id=? AND worker_id=? AND status='in_progress'",
        params![payload.to_string(), expected.parent(), expected.worker],
    )? != 1 {
        return Err("glossary task ownership lost".into());
    }
    Ok(())
}
