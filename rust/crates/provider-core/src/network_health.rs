//! Session-wide availability state, separate from request scheduling and quota.
use serde_json::{json, Value};
use std::collections::VecDeque;

#[derive(Clone, Copy)]
pub struct Config {
    pub max_inflight: usize,
    pub start_interval: f64,
    pub circuit_threshold: usize,
    pub circuit_base_delay: f64,
    pub max_circuit_delay: f64,
    pub recovery_successes: usize,
    pub rolling_window: usize,
    pub health_min_samples: usize,
    pub degraded_error_ratio: f64,
    pub circuit_error_ratio: f64,
}

impl Config {
    pub fn new(max_inflight: usize, start_interval: f64) -> Self {
        Self {
            max_inflight,
            start_interval,
            circuit_threshold: 3,
            circuit_base_delay: 2.0,
            max_circuit_delay: 60.0,
            recovery_successes: 4,
            rolling_window: 20,
            health_min_samples: 6,
            degraded_error_ratio: 0.20,
            circuit_error_ratio: 0.50,
        }
    }

    fn normalized(mut self) -> Self {
        self.max_inflight = self.max_inflight.max(1);
        self.start_interval = self.start_interval.max(0.0);
        self.circuit_threshold = self.circuit_threshold.max(1);
        self.circuit_base_delay = self.circuit_base_delay.max(0.01);
        self.max_circuit_delay = self.max_circuit_delay.max(self.circuit_base_delay);
        self.recovery_successes = self.recovery_successes.max(1);
        self.rolling_window = self.rolling_window.max(4);
        self.health_min_samples = self.health_min_samples.max(2);
        self.degraded_error_ratio = self.degraded_error_ratio.clamp(0.0, 1.0);
        self.circuit_error_ratio = self
            .circuit_error_ratio
            .clamp(self.degraded_error_ratio, 1.0);
        self
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub(crate) enum State {
    Healthy,
    Degraded,
    Open,
    HalfOpen,
}

impl State {
    pub(crate) fn name(self) -> &'static str {
        match self {
            Self::Healthy => "healthy",
            Self::Degraded => "degraded",
            Self::Open => "open",
            Self::HalfOpen => "half_open",
        }
    }
}

#[derive(Clone, Copy)]
pub enum Outcome {
    Success,
    NetworkError,
    ProviderError,
    Neutral,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Scope {
    Network,
    Provider,
}

impl Scope {
    fn name(self) -> &'static str {
        match self {
            Self::Network => "network",
            Self::Provider => "provider",
        }
    }
}

pub(crate) struct Health {
    config: Config,
    pub(crate) max_inflight: usize,
    pub(crate) interval: f64,
    pub(crate) open_until: f64,
    network_streak: usize,
    provider_streak: usize,
    success_streak: usize,
    trip_count: usize,
    scope: Option<Scope>,
    recent: VecDeque<bool>,
}

impl Health {
    pub(crate) fn new(config: Config) -> Self {
        let config = config.normalized();
        Self {
            max_inflight: config.max_inflight,
            interval: config.start_interval,
            config,
            open_until: 0.0,
            network_streak: 0,
            provider_streak: 0,
            success_streak: 0,
            trip_count: 0,
            scope: None,
            recent: VecDeque::new(),
        }
    }

    fn ratio(&self) -> f64 {
        if self.recent.is_empty() {
            return 0.0;
        }
        self.recent.iter().filter(|v| **v).count() as f64 / self.recent.len() as f64
    }

    fn sampled(&self) -> bool {
        self.recent.len() >= self.config.health_min_samples
    }

    fn record(&mut self, failed: bool) {
        if self.recent.len() >= self.config.rolling_window {
            self.recent.pop_front();
        }
        self.recent.push_back(failed);
    }

    pub(crate) fn state(&self, now: f64) -> State {
        if now < self.open_until {
            State::Open
        } else if self.network_streak.max(self.provider_streak) >= self.config.circuit_threshold {
            State::HalfOpen
        } else if self.max_inflight < self.config.max_inflight
            || self.interval > self.config.start_interval
            || (self.sampled() && self.ratio() >= self.config.degraded_error_ratio)
        {
            State::Degraded
        } else {
            State::Healthy
        }
    }

    pub(crate) fn label(&self, now: f64) -> &'static str {
        let provider = self
            .scope
            .unwrap_or(if self.provider_streak > self.network_streak {
                Scope::Provider
            } else {
                Scope::Network
            })
            == Scope::Provider;
        match (self.state(now), provider, self.success_streak > 0) {
            (State::Open, true, _) => "PROVIDER_UNAVAILABLE",
            (State::Open, false, _) => "OFFLINE",
            (State::HalfOpen, true, _) => "PROVIDER_PROBING",
            (State::HalfOpen, false, _) => "PROBING",
            (State::Degraded, true, true) => "PROVIDER_RECOVERING",
            (State::Degraded, false, true) => "RECOVERING",
            (State::Degraded, true, false) => "PROVIDER_DEGRADED",
            (State::Degraded, false, false) => "DEGRADED",
            _ => "HEALTHY",
        }
    }

    pub(crate) fn update_limits(&mut self, now: f64, max_inflight: usize, interval: f64) {
        let healthy = self.state(now) == State::Healthy;
        self.config.max_inflight = max_inflight.max(1);
        self.config.start_interval = interval.max(0.0);
        if healthy {
            self.max_inflight = self.config.max_inflight;
            self.interval = self.config.start_interval;
        } else {
            self.max_inflight = self.max_inflight.min(self.config.max_inflight);
            self.interval = self.interval.max(self.config.start_interval);
        }
    }

    fn fail(&mut self, now: f64, scope: Scope, retry_after: f64, jitter: impl FnOnce(f64) -> f64) {
        self.record(true);
        self.scope = Some(scope);
        let streak = if scope == Scope::Provider {
            self.provider_streak += 1;
            self.network_streak = 0;
            self.provider_streak
        } else {
            self.network_streak += 1;
            self.provider_streak = 0;
            self.network_streak
        };
        self.success_streak = 0;
        self.max_inflight = (self.max_inflight / 2).max(1);
        let next = if self.interval > 0.0 {
            self.interval * 1.7
        } else {
            0.25
        };
        self.interval = next
            .max(self.config.start_interval)
            .min(self.config.start_interval.max(2.0));
        if streak >= self.config.circuit_threshold
            || (self.sampled() && self.ratio() >= self.config.circuit_error_ratio)
        {
            self.trip(now, scope, retry_after, jitter);
        }
    }

    fn trip(&mut self, now: f64, scope: Scope, retry_after: f64, jitter: impl FnOnce(f64) -> f64) {
        self.trip_count += 1;
        let exponent = self.trip_count.saturating_sub(1).min(1023) as i32;
        let raw = (self.config.circuit_base_delay * 2.0f64.powi(exponent))
            .min(self.config.max_circuit_delay);
        let raw = if scope == Scope::Provider {
            raw.max(retry_after.max(0.0))
                .min(self.config.max_circuit_delay)
        } else {
            raw
        };
        let delay = jitter(raw).max(0.05).min(self.config.max_circuit_delay);
        self.open_until = self.open_until.max(now + delay);
    }

    fn succeed(&mut self, now: f64, probe: bool) {
        self.record(false);
        self.network_streak = 0;
        self.provider_streak = 0;
        if probe || now >= self.open_until {
            self.open_until = 0.0;
        }
        self.success_streak += 1;
        if self.success_streak < self.config.recovery_successes {
            return;
        }
        self.success_streak = 0;
        if self.max_inflight < self.config.max_inflight {
            self.max_inflight += 1;
        }
        if self.interval > self.config.start_interval {
            self.interval = (self.interval * 0.80).max(self.config.start_interval);
        }
        if self.sampled() && self.ratio() < self.config.degraded_error_ratio {
            self.trip_count = 0;
        } else {
            self.trip_count = self.trip_count.saturating_sub(1);
        }
    }

    pub(crate) fn finish(
        &mut self,
        now: f64,
        outcome: Outcome,
        probe: bool,
        retry_after: f64,
        jitter: impl FnOnce(f64) -> f64,
    ) {
        match outcome {
            Outcome::NetworkError => self.fail(now, Scope::Network, retry_after, jitter),
            Outcome::ProviderError => self.fail(now, Scope::Provider, retry_after, jitter),
            Outcome::Success => self.succeed(now, probe),
            Outcome::Neutral => {}
        }
        if self.state(now) == State::Healthy {
            self.scope = None;
        }
    }

    pub(crate) fn snapshot(&self, now: f64) -> Value {
        json!({
            "state": self.state(now).name(),
            "health_state": self.label(now),
            "base_max_inflight": self.config.max_inflight,
            "max_inflight": self.max_inflight,
            "start_interval_seconds": self.interval,
            "network_error_streak": self.network_streak,
            "provider_error_streak": self.provider_streak,
            "failure_scope": self.scope.map(Scope::name),
            "success_streak": self.success_streak,
            "circuit_trip_count": self.trip_count,
            "recent_samples": self.recent.len(),
            "recent_error_ratio": self.ratio(),
            "circuit_remaining": (self.open_until - now).max(0.0)
        })
    }
}
