//! Session-wide pacing and inflight admission. Never hold the owner lock
//! during network I/O; finish each granted permit exactly once.
pub use crate::network_health::{Config, Outcome};
use crate::{
    network_health::{Health, State},
    scheduler::priority,
    Result,
};
use serde_json::{json, Value};
use std::collections::{BTreeMap, HashMap};

struct Waiter {
    ticket: u64,
    role: String,
    priority: i64,
    created: f64,
}

pub struct Permit {
    id: u64,
    data: Value,
}

impl Permit {
    pub fn data(&self) -> &Value {
        &self.data
    }
}

pub enum Admission {
    Granted(Permit),
    Wait(f64),
}

pub struct Controller {
    health: Health,
    last_start: Option<f64>,
    probe_inflight: bool,
    active: HashMap<u64, bool>,
    waiters: BTreeMap<u64, Waiter>,
    next_ticket: u64,
    next_permit: u64,
}

impl Controller {
    pub fn new(config: Config) -> Self {
        Self {
            health: Health::new(config),
            last_start: None,
            probe_inflight: false,
            active: HashMap::new(),
            waiters: BTreeMap::new(),
            next_ticket: 1,
            next_permit: 1,
        }
    }

    pub fn update_limits(&mut self, now: f64, max_inflight: usize, interval: f64) {
        self.health.update_limits(now, max_inflight, interval);
    }

    pub fn enqueue(&mut self, now: f64, role: &str) -> u64 {
        let ticket = self.next_ticket;
        self.next_ticket += 1;
        self.waiters.insert(
            ticket,
            Waiter {
                ticket,
                role: role.to_owned(),
                priority: priority(role),
                created: now,
            },
        );
        ticket
    }

    pub fn cancel(&mut self, ticket: u64) -> bool {
        self.waiters.remove(&ticket).is_some()
    }

    pub fn winner(&self, now: f64) -> Option<u64> {
        let aging = self.health.interval.max(1.0);
        self.waiters
            .values()
            .min_by(|a, b| {
                let aged =
                    |w: &Waiter| (w.priority - ((now - w.created).max(0.0) / aging) as i64).max(0);
                aged(a)
                    .cmp(&aged(b))
                    .then_with(|| a.created.total_cmp(&b.created))
                    .then_with(|| a.ticket.cmp(&b.ticket))
            })
            .map(|w| w.ticket)
    }

    pub fn poll(&mut self, now: f64, ticket: u64) -> Result<Admission> {
        if !self.waiters.contains_key(&ticket) {
            return Err("unknown network ticket".into());
        }
        let state = self.health.state(now);
        let spacing = self
            .last_start
            .filter(|_| self.health.interval > 0.0)
            .map(|last| last + self.health.interval)
            .unwrap_or(0.0);
        let max = if state == State::HalfOpen {
            1
        } else {
            self.health.max_inflight
        };
        let winner = self.winner(now) == Some(ticket);
        let probe_blocked = state == State::HalfOpen && self.probe_inflight;
        let ready =
            state != State::Open && !probe_blocked && self.active.len() < max && now >= spacing;
        if winner && ready {
            let waiter = self
                .waiters
                .remove(&ticket)
                .ok_or("missing network waiter")?;
            return Ok(Admission::Granted(self.grant(now, waiter, state, max)));
        }
        let delay = if state == State::Open {
            (self.health.open_until - now).max(0.01)
        } else if winner && now < spacing {
            (spacing - now).max(0.01)
        } else {
            0.05
        };
        Ok(Admission::Wait(delay.min(0.20)))
    }

    fn grant(&mut self, now: f64, waiter: Waiter, state: State, max: usize) -> Permit {
        let id = self.next_permit;
        self.next_permit += 1;
        let probe = state == State::HalfOpen;
        self.active.insert(id, probe);
        self.last_start = Some(now);
        self.probe_inflight |= probe;
        Permit {
            id,
            data: json!({"permit_id":id,"request_role":waiter.role,
                "waited_seconds":(now-waiter.created).max(0.0),"granted_at":now,
                "inflight_at_grant":self.active.len(),"max_inflight":max,
                "start_interval_seconds":self.health.interval,"state":state.name(),"is_probe":probe}),
        }
    }

    pub fn finish(
        &mut self,
        now: f64,
        permit: Option<&Permit>,
        outcome: Outcome,
        retry_after: f64,
        jitter: impl FnOnce(f64) -> f64,
    ) -> Value {
        let previous = self.health.state(now);
        let previous_label = self.health.label(now);
        let probe = permit.and_then(|p| self.active.remove(&p.id));
        if let Some(probe) = probe {
            if probe {
                self.probe_inflight = false;
            }
            self.health.finish(now, outcome, probe, retry_after, jitter);
        }
        let changed =
            self.health.state(now) != previous || self.health.label(now) != previous_label;
        self.snapshot_with(now, Some(previous.name()), changed, Some(previous_label))
    }

    fn snapshot_with(
        &self,
        now: f64,
        previous: Option<&str>,
        changed: bool,
        previous_label: Option<&str>,
    ) -> Value {
        let mut result = self.health.snapshot(now);
        result["previous_state"] = json!(previous);
        result["previous_health_state"] = json!(previous_label);
        result["state_changed"] = json!(changed);
        result["inflight"] = json!(self.active.len());
        result["queue_depth"] = json!(self.waiters.len());
        result["probe_inflight"] = json!(self.probe_inflight);
        result
    }

    pub fn snapshot(&self, now: f64) -> Value {
        self.snapshot_with(now, None, false, None)
    }
}
