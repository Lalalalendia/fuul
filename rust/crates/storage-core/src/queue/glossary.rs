//! Original two-phase glossary queue. Evidence and canonical decisions
//! are settled atomically with the owned task. No provider I/O.
mod discovery;
mod history;
mod phase;
mod source;

use super::{finalization::{view, Finalization}, state::Queue};
use crate::Result;
use rusqlite::{params, Connection};

pub use discovery::DiscoveryReply;
pub use history::CanonizationReply;
pub use source::DiscoverySource;

fn owned(conn: &Connection, expected: &Finalization, phase: &str) -> Result<bool> {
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

fn complete(conn: &Connection, expected: &Finalization) -> Result<()> {
    if conn.execute(
        "UPDATE tasks SET status='completed' WHERE task_id=? AND worker_id=? AND status='in_progress'",
        params![expected.parent(), expected.worker],
    )? != 1 {
        return Err("glossary task ownership lost".into());
    }
    Ok(())
}

#[cfg(test)]
mod tests;
