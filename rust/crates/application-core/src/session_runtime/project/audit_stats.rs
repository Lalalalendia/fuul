//! Session-local deduplication and outcome counters; no paid retry policy.
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, HashSet, VecDeque},
    sync::Mutex,
};

#[derive(Clone, Copy, PartialEq, Eq, Hash)]
pub(super) enum Kind {
    Audit,
    Repair,
}

pub(super) struct Work {
    pub kind: Kind,
    pub chapter: String,
    pub revision: i64,
}

#[derive(Default)]
struct State {
    revisions: HashSet<i64>,
    outcomes: BTreeMap<&'static str, usize>,
    seen_work: HashSet<(Kind, i64)>,
    pending: VecDeque<Work>,
    repairs: BTreeMap<&'static str, usize>,
}

#[derive(Default)]
pub(super) struct AuditStats {
    state: Mutex<State>,
}

impl AuditStats {
    pub fn reserve(&self, revision: i64) -> bool {
        self.state
            .lock()
            .is_ok_and(|mut state| state.revisions.insert(revision))
    }

    pub fn record(&self, outcome: &'static str) {
        if let Ok(mut state) = self.state.lock() {
            *state.outcomes.entry(outcome).or_default() += 1;
        }
    }

    pub fn enqueue(&self, work: Work) -> bool {
        self.state.lock().is_ok_and(|mut state| {
            if !state.seen_work.insert((work.kind, work.revision)) {
                return false;
            }
            state.pending.push_back(work);
            true
        })
    }

    pub fn has_work(&self) -> bool {
        self.state
            .lock()
            .is_ok_and(|state| !state.pending.is_empty())
    }

    pub fn next(&self) -> Option<Work> {
        self.state.lock().ok()?.pending.pop_front()
    }

    pub fn repair_record(&self, outcome: &'static str) {
        if let Ok(mut state) = self.state.lock() {
            *state.repairs.entry(outcome).or_default() += 1;
        }
    }

    pub fn report(&self, enabled: bool) -> Value {
        match self.state.lock() {
            Ok(state) => json!({"semantic_audit":{"enabled":enabled,
                "selected_revisions":state.revisions.len(),"outcomes":state.outcomes},
                "targeted_repair":{"outcomes":state.repairs},"quality_work_remaining_in_session":state.pending.len()}),
            Err(_) => json!({"semantic_audit":{"enabled":enabled,"status":"REPORT_UNAVAILABLE"}}),
        }
    }
}
