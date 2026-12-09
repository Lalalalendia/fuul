//! Session-local main -> bounded safety flush -> final drain policy.
//! This chooses when repair work may be attempted, not when RPD is consumed.
use serde_json::{json, Value};
use std::sync::Mutex;

mod config;
use config::Config;

#[derive(Default)]
struct Safety {
    owner: String,
    target: i64,
    budget: i64,
    used: i64,
    reason: String,
}

struct State {
    config: Config,
    progress: i64,
    last_flush: i64,
    safety: Option<Safety>,
    final_announced: bool,
}

pub struct RecoveryPolicy {
    inner: Mutex<State>,
}

impl RecoveryPolicy {
    pub fn new(config: &Value) -> Self {
        Self {
            inner: Mutex::new(State {
                config: Config::new(config),
                progress: 0,
                last_flush: 0,
                safety: None,
                final_announced: false,
            }),
        }
    }

    pub fn note_progress(&self, units: i64) -> i64 {
        if units <= 0 {
            return 0;
        }
        let mut state = self.inner.lock().expect("recovery policy poisoned");
        state.progress = state.progress.saturating_add(units);
        state.progress
    }

    pub fn note_pack_started(&self, worker: &str, mode: &str) {
        if mode != "safety" {
            return;
        }
        let mut state = self.inner.lock().expect("recovery policy poisoned");
        if let Some(safety) = state.safety.as_mut() {
            if safety.owner == worker {
                safety.used = safety.used.saturating_add(1);
            }
        }
    }

    /// The manager supplies a coherent queue view and remaining RPD across
    /// eligible keys. Other workers continue primary work during safety mode.
    pub fn decide(&self, worker: &str, view: &Value, remaining: Option<i64>, now: f64) -> Value {
        let mut state = self.inner.lock().expect("recovery policy poisoned");
        state.decide(worker, view, remaining, now)
    }

    /// Release the safety owner only when its worker has been stopped and
    /// rescued. Preserve already-used pack budget for the successor.
    pub fn release_owner(&self, worker: &str) {
        let mut state = self.inner.lock().expect("recovery policy poisoned");
        if let Some(safety) = state.safety.as_mut() {
            if safety.owner == worker {
                safety.owner.clear();
            }
        }
    }
}

pub fn primary_units(payload: &Value) -> i64 {
    match payload[0].as_str().unwrap_or("") {
        "epub" => i64::from(!payload[3]["recovery_checkpoint"].is_object()),
        "epub_batch" => payload[2].as_array().map_or(1, |items| {
            i64::try_from(items.len()).unwrap_or(i64::MAX).max(1)
        }),
        "raw_text_translation" => 1,
        _ => 0,
    }
}

impl State {
    fn stop_safety(&mut self) {
        if self.safety.take().is_some() {
            self.last_flush = self.progress;
        }
    }

    fn decide(&mut self, worker: &str, view: &Value, remaining: Option<i64>, now: f64) -> Value {
        let summary = &view["summary"];
        let pending = summary["pending_count"].as_i64().unwrap_or(0).max(0);
        if pending == 0 {
            self.stop_safety();
            return json!({"process":false,"mode":"idle","pending_count":0});
        }
        if !self.config.enabled {
            return json!({"process":true,"mode":"legacy","pending_count":pending});
        }
        if view["primary_active"] != true {
            self.safety = None;
            let announce = !self.final_announced;
            self.final_announced = true;
            return json!({"process":true,"mode":"final","pending_count":pending,"announcement":announce.then(|| format!("[RECOVERY-FINAL] Основной перевод завершен; начинаю финальный recovery drain. pending={pending}."))});
        }
        let age = summary["oldest_pending_created_at"]
            .as_f64()
            .map_or(0.0, |created| (now - created).max(0.0));
        if self.safety.is_some() {
            return self.continue_safety(worker, pending, age);
        }
        self.start_safety(worker, pending, age, remaining)
    }

    fn continue_safety(&mut self, worker: &str, pending: i64, age: f64) -> Value {
        let safety = self.safety.as_mut().expect("active safety");
        if pending <= safety.target || safety.used >= safety.budget {
            let reason = if pending <= safety.target {
                "low-water"
            } else {
                "RPD safety budget"
            };
            let announcement = format!(
                "[RECOVERY-SAFETY] Промежуточный drain завершен ({reason}): pending={pending}, packs={}/{}. Возвращаю приоритет основному переводу.",
                safety.used, safety.budget
            );
            self.stop_safety();
            return json!({"process":false,"mode":"deferred","pending_count":pending,
                "announcement":announcement,"oldest_age_seconds":age});
        }
        if safety.owner.is_empty() {
            safety.owner = worker.to_owned();
        }
        safety.decision(worker, pending, age)
    }

    fn start_safety(
        &mut self,
        worker: &str,
        pending: i64,
        age: f64,
        remaining: Option<i64>,
    ) -> Value {
        let progress = self.progress.saturating_sub(self.last_flush);
        let Some((reason, target)) = self.config.trigger(pending, progress, age) else {
            return json!({"process":false,"mode":"deferred","pending_count":pending,
                "progress_since_flush":progress,"oldest_age_seconds":age});
        };
        let budget = self.config.budget(remaining);
        let safety = Safety {
            owner: worker.to_owned(),
            target,
            budget,
            reason,
            ..Safety::default()
        };
        let mut decision = safety.decision(worker, pending, age);
        decision["announcement"] = json!(format!(
            "[RECOVERY-SAFETY] Страховочный drain: {}; pending={pending}, target={target}, budget={budget} pack(s). Остальные workers продолжают основной перевод.",
            safety.reason
        ));
        self.safety = Some(safety);
        decision
    }
}

impl Safety {
    fn decision(&self, worker: &str, pending: i64, age: f64) -> Value {
        json!({"process":self.owner==worker,"mode":"safety","pending_count":pending,
            "reason":self.reason,"oldest_age_seconds":age,"pack_budget":self.budget,"packs_used":self.used})
    }
}

#[cfg(test)]
mod tests;
