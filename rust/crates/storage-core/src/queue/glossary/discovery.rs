//! Save only source-evidenced entries from the exact owned discovery reply.
use super::super::{finalization::Finalization, state::Queue};
use super::{
    ownership::{complete, owned},
    phase,
    selection::{self, DiscoveryReply},
    source::DiscoverySource,
};
use crate::Result;
use fuul_source_core::glossary_discovery as g;
use rusqlite::{params, Connection};
use serde_json::{json, Value};

fn save(conn: &Connection, task: &str, candidates: &[Value], partial: bool) -> Result<()> {
    conn.execute(
        "DELETE FROM glossary_discovery_results WHERE task_id=?",
        [task],
    )?;
    for (index, candidate) in candidates.iter().enumerate() {
        let key = g::source_key(candidate["original"].as_str().ok_or("missing original")?);
        if key.is_empty() {
            continue;
        }
        conn.execute(
            "INSERT OR REPLACE INTO glossary_discovery_results
             (task_id,candidate_order,normalized_original,partial,candidate_json) VALUES (?,?,?,?,?)",
            params![task,i64::try_from(index)?,key,partial,serde_json::to_string(candidate)?],
        )?;
    }
    Ok(())
}

fn settle(
    conn: &Connection,
    expected: &Finalization,
    source: &DiscoverySource,
    reply: DiscoveryReply<'_>,
) -> Result<Value> {
    let (existing, partial, stats) = selection::prepare(conn, source, &reply)?;
    save(conn, expected.parent(), &existing, partial)?;
    complete(conn, expected)?;
    let transition = phase::enqueue(conn, reply.canonization_batch_size)?;
    Ok(json!({"status":"GLOSSARY_DISCOVERY_SETTLED","discovery":stats,"transition":transition}))
}

impl Queue {
    /// Compare the exact source capture again before committing evidence and
    /// completion. Stale workers never write, and a failed commit leaves the
    /// original task available for retry of the retained reply.
    pub fn settle_glossary_discovery(
        &self,
        expected: &Finalization,
        source: &DiscoverySource,
        reply: DiscoveryReply<'_>,
    ) -> Result<Option<Value>> {
        selection::mode(reply.mode)?;
        self.write(|tx| {
            if !owned(tx, expected, "discovery")? {
                return Ok(None);
            }
            source.check(expected.payload())?;
            settle(tx, expected, source, reply).map(Some)
        })
    }

    /// The manager also calls this after a terminal discovery failure and
    /// after restoring a snapshot, to close a completed discovery barrier.
    pub fn enqueue_glossary_canonization(&self, batch_size: i64) -> Result<Value> {
        self.write(|tx| phase::enqueue(tx, batch_size))
    }
}
