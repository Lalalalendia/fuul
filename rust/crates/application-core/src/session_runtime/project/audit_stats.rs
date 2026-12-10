//! Session-local deduplication and outcome counters; no paid retry policy.
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, HashSet},
    sync::Mutex,
};

#[derive(Default)]
struct State {
    revisions: HashSet<i64>,
    outcomes: BTreeMap<&'static str, usize>,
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

    pub fn report(&self, enabled: bool) -> Value {
        match self.state.lock() {
            Ok(state) => json!({"semantic_audit":{"enabled":enabled,
                "selected_revisions":state.revisions.len(),"outcomes":state.outcomes}}),
            Err(_) => json!({"semantic_audit":{"enabled":enabled,"status":"REPORT_UNAVAILABLE"}}),
        }
    }
}
