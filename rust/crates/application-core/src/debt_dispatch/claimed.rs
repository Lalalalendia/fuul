//! Release only still-owned debt IDs. Dropping an in-flight future never
//! leaves claimed work permanently stranded in the live queue.
use crate::{
    key_admission::wall_time,
    types::{Error, Result},
};
use fuul_storage_core::queue::Queue;
use serde_json::{Map, Value};
use std::collections::BTreeSet;

pub(super) struct Claimed<'a> {
    queue: &'a Queue,
    worker: &'a str,
    pending: BTreeSet<String>,
    initial_time: f64,
}

impl<'a> Claimed<'a> {
    pub(super) fn new(queue: &'a Queue, worker: &'a str, rows: &[Value], now: f64) -> Self {
        let pending = rows
            .iter()
            .filter_map(|row| row["debt_id"].as_str().map(str::to_owned))
            .collect();
        Self {
            queue,
            worker,
            pending,
            initial_time: now,
        }
    }

    pub(super) fn commit(
        &mut self,
        accepted: &Map<String, Value>,
        errors: &Map<String, Value>,
    ) -> Result<Value> {
        if accepted
            .keys()
            .chain(errors.keys())
            .any(|id| !self.pending.contains(id))
        {
            return Err(Error::Admission);
        }
        let result = self
            .queue
            .complete_debts(self.worker, accepted, errors, wall_time()?)
            .map_err(|_| Error::Storage)?;
        for id in accepted.keys().chain(errors.keys()) {
            self.pending.remove(id);
        }
        Ok(result)
    }

    pub(super) fn release(&mut self, ids: &[String], reason: &str) -> Result<usize> {
        let ids: Vec<_> = ids
            .iter()
            .filter(|id| self.pending.contains(*id))
            .cloned()
            .collect();
        if ids.is_empty() {
            return Ok(0);
        }
        let changed = self
            .queue
            .release_debts(self.worker, &ids, reason, wall_time()?)
            .map_err(|_| Error::Storage)?;
        for id in ids {
            self.pending.remove(&id);
        }
        Ok(changed)
    }

    pub(super) fn release_all(&mut self, reason: &str) -> Result<usize> {
        let ids: Vec<_> = self.pending.iter().cloned().collect();
        self.release(&ids, reason)
    }
}

impl Drop for Claimed<'_> {
    fn drop(&mut self) {
        if !self.pending.is_empty() {
            let ids: Vec<_> = self.pending.iter().cloned().collect();
            // The RPD transaction may already have committed; never refund it
            // merely because the owner cancelled the future.
            let now = wall_time().unwrap_or(self.initial_time);
            let _ = self.queue.release_debts(
                self.worker,
                &ids,
                "NON_COUNTABLE cancelled or interrupted debt dispatcher",
                now,
            );
        }
    }
}
