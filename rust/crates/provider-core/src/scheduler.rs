//! Per-bucket monotonic admission state. Caller supplies clock and serializes
//! transitions; no sleeping while holding a lock. Only pre-provider permits
//! may be refunded. RPD is checked separately at the actual provider start.
use crate::Result;
use serde_json::{json, Value};
use std::collections::{BTreeMap, VecDeque};

#[derive(Clone, Copy)]
pub struct Limits {
    pub rpm: i64,
    pub tpm: i64,
    pub rps: f64,
}

impl Limits {
    pub fn new(rpm: i64, tpm: i64, rps: f64) -> Self {
        Self {
            rpm: rpm.max(0),
            tpm: tpm.max(0),
            rps: rps.max(0.0),
        }
    }

    fn interval(self) -> f64 {
        let rpm = if self.rpm > 0 {
            60.0 / self.rpm as f64
        } else {
            0.0
        };
        let rps = if self.rps > 0.0 { 1.0 / self.rps } else { 0.0 };
        rpm.max(rps)
    }
}

pub(crate) fn priority(role: &str) -> i64 {
    match role {
        "repair_verify" => 0,
        "missing_unit_repair"
        | "missing_repair"
        | "alignment_repair"
        | "completeness_repair"
        | "translation_recovery" => 1,
        "targeted_repair" | "deterministic_repair" => 2,
        "semantic_audit" | "book_consistency" => 3,
        "consistency" | "glossary" => 4,
        "warmup" => 6,
        _ => 5,
    }
}

struct Waiter {
    ticket: u64,
    role: String,
    priority: i64,
    created: f64,
    depth: usize,
    tokens: i64,
}

pub struct Permit {
    id: u64,
    previous_time: f64,
    previous_has: bool,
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

pub struct Scheduler {
    limits: Limits,
    aging: Option<f64>,
    last_time: f64,
    has_request: bool,
    cooldown: f64,
    tokens: VecDeque<(f64, i64, u64)>,
    waiters: BTreeMap<u64, Waiter>,
    next_ticket: u64,
    next_permit: u64,
    last_permit: Option<u64>,
}

impl Scheduler {
    pub fn new(limits: Limits, aging: Option<f64>) -> Self {
        Self {
            limits,
            aging,
            last_time: 0.0,
            has_request: false,
            cooldown: 0.0,
            tokens: VecDeque::new(),
            waiters: BTreeMap::new(),
            next_ticket: 1,
            next_permit: 1,
            last_permit: None,
        }
    }

    fn aging_seconds(&self) -> f64 {
        self.aging
            .map(|v| v.max(0.01))
            .unwrap_or_else(|| self.limits.interval().max(1.0))
    }

    fn prune(&mut self, now: f64) {
        while self.tokens.front().is_some_and(|e| e.0 <= now - 60.0) {
            self.tokens.pop_front();
        }
    }

    fn tpm_ready(&mut self, now: f64, tokens: i64) -> f64 {
        self.prune(now);
        if self.limits.tpm <= 0 || tokens <= 0 {
            return 0.0;
        }
        let used: i64 = self.tokens.iter().map(|e| e.1).sum();
        let required = used.saturating_add(tokens) - self.limits.tpm;
        if required <= 0 {
            return 0.0;
        }
        let mut released = 0i64;
        for (timestamp, cost, _) in &self.tokens {
            released = released.saturating_add(*cost);
            if released >= required {
                return timestamp + 60.0;
            }
        }
        now + 60.0
    }

    fn ready_at(&mut self, now: f64, tokens: i64) -> f64 {
        let interval = self.limits.interval();
        let spacing = if self.has_request && interval > 0.0 {
            self.last_time + interval
        } else {
            0.0
        };
        spacing.max(self.cooldown).max(self.tpm_ready(now, tokens))
    }

    pub fn enqueue(&mut self, now: f64, role: &str, tokens: i64) -> Result<u64> {
        let tokens = tokens.max(0);
        if self.limits.tpm > 0 && tokens > self.limits.tpm {
            return Err(format!(
                "Request token budget {tokens} exceeds TPM limit {}.",
                self.limits.tpm
            )
            .into());
        }
        let ticket = self.next_ticket;
        self.next_ticket += 1;
        self.waiters.insert(
            ticket,
            Waiter {
                ticket,
                role: role.to_owned(),
                priority: priority(role),
                created: now,
                depth: self.waiters.len() + 1,
                tokens,
            },
        );
        Ok(ticket)
    }

    pub fn winner(&self, now: f64) -> Option<u64> {
        let aging = self.aging_seconds();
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

    pub fn cancel(&mut self, ticket: u64) -> bool {
        self.waiters.remove(&ticket).is_some()
    }

    pub fn poll(&mut self, now: f64, ticket: u64) -> Result<Admission> {
        if !self.waiters.contains_key(&ticket) {
            return Err("unknown scheduler ticket".into());
        }
        let winner = self.winner(now).ok_or("missing scheduler waiter")?;
        let ready = self.ready_at(now, self.waiters[&winner].tokens);
        if winner == ticket && now >= ready {
            let waiter = self
                .waiters
                .remove(&ticket)
                .ok_or("missing scheduler waiter")?;
            return Ok(Admission::Granted(self.grant(now, waiter)));
        }
        let delay = if winner == ticket {
            (ready - now).max(0.01)
        } else {
            0.05
        };
        Ok(Admission::Wait(delay.min(0.20)))
    }

    fn grant(&mut self, now: f64, waiter: Waiter) -> Permit {
        let id = self.next_permit;
        self.next_permit += 1;
        self.last_permit = Some(id);
        let previous_time = self.last_time;
        let previous_has = self.has_request;
        self.last_time = now;
        self.has_request = true;
        if waiter.tokens > 0 && self.limits.tpm > 0 {
            self.tokens.push_back((now, waiter.tokens, id));
        }
        Permit {
            id,
            previous_time,
            previous_has,
            data: json!({
                "permit_id":id,"request_role":waiter.role,"waited_seconds":(now-waiter.created).max(0.0),
                "queue_depth":waiter.depth,"granted_at":now,"rpm_limit":self.limits.rpm,
                "tpm_limit":self.limits.tpm,"rps_limit":self.limits.rps,"interval_seconds":self.limits.interval(),
                "token_cost":waiter.tokens,"previous_last_request_time":previous_time,"previous_has_request":previous_has
            }),
        }
    }

    pub fn refund(&mut self, permit: &Permit) -> bool {
        let before = self.tokens.len();
        self.tokens.retain(|e| e.2 != permit.id);
        let timing = self.last_permit == Some(permit.id);
        if timing {
            self.last_time = permit.previous_time;
            self.has_request = permit.previous_has;
            self.last_permit = None;
        }
        before != self.tokens.len() || timing
    }

    pub fn cooldown(&mut self, now: f64, delay: f64) -> f64 {
        self.cooldown = self.cooldown.max(now + delay.max(0.0));
        self.cooldown
    }

    pub fn reset(&mut self) {
        self.last_time = 0.0;
        self.has_request = false;
        self.cooldown = 0.0;
        self.tokens.clear();
        self.last_permit = None;
    }

    pub fn decrease_rpm(&mut self, percentage: f64) {
        let reduction = (self.limits.rpm as f64 * (percentage / 100.0)) as i64;
        self.limits.rpm = (self.limits.rpm - reduction.max(1)).max(1);
    }

    pub fn set_rpm(&mut self, rpm: i64) {
        if rpm > 0 {
            self.limits.rpm = rpm;
        }
    }

    pub fn set_tpm(&mut self, tpm: i64) {
        self.limits.tpm = tpm.max(0);
    }

    pub fn set_rps(&mut self, rps: f64) {
        self.limits.rps = rps.max(0.0);
    }

    pub fn tighten(&mut self, configured: Limits) {
        if configured.rpm > 0 && (self.limits.rpm <= 0 || configured.rpm < self.limits.rpm) {
            self.set_rpm(configured.rpm);
        }
        if configured.tpm > 0 && (self.limits.tpm <= 0 || configured.tpm < self.limits.tpm) {
            self.set_tpm(configured.tpm);
        }
        if configured.rps > 0.0 && (self.limits.rps <= 0.0 || configured.rps < self.limits.rps) {
            self.set_rps(configured.rps);
        }
    }

    pub fn delay_next(&mut self, now: f64, delay: f64) {
        let next = now + delay.max(0.0);
        self.last_time = next - self.limits.interval();
        self.has_request = true;
        self.cooldown = self.cooldown.max(next);
    }

    pub fn sync_time(&mut self, timestamp: f64) {
        self.last_time = timestamp;
        self.has_request = true;
    }

    pub fn can_proceed(&mut self, now: f64) -> bool {
        if now < self.ready_at(now, 0) {
            return false;
        }
        self.last_time = now;
        self.has_request = true;
        true
    }

    pub fn snapshot(&mut self, now: f64) -> Value {
        self.prune(now);
        let used: i64 = self.tokens.iter().map(|e| e.1).sum();
        let remaining = (self.limits.tpm > 0).then(|| (self.limits.tpm - used).max(0));
        let next = (self.ready_at(now, 0) - now).max(0.0);
        json!({"rpm_limit":self.limits.rpm,"tpm_limit":self.limits.tpm,"rps_limit":self.limits.rps,
            "tpm_reserved":used,"tpm_remaining":remaining,"interval_seconds":self.limits.interval(),
            "queue_depth":self.waiters.len(),"next_allowed_in":next,
            "cooldown_remaining":(self.cooldown-now).max(0.0),"last_request_time":self.last_time})
    }
}
