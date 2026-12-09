//! A session owner must serialize access to this state across workers.
use crate::{catalog::Catalog, text, truth};
use serde_json::{json, Value};

pub struct Failover {
    state: Value,
    chain: Vec<String>,
    enabled: bool,
    threshold: i64,
}

impl Failover {
    pub fn new(policy: &Value, initial: &str) -> Self {
        let chain = policy["chain"]
            .as_array()
            .into_iter()
            .flatten()
            .map(|v| text(v).trim().to_owned())
            .filter(|s| !s.is_empty())
            .collect();
        Self {
            state: json!({"base_model_id":initial,"active_model_id":initial,
                "provider_error_streak":0,"switch_count":0,"last_failure":null}),
            chain,
            enabled: truth(&policy["enabled"]),
            threshold: policy["provider_error_threshold"]
                .as_i64()
                .or_else(|| policy["provider_error_threshold"].as_str()?.parse().ok())
                .filter(|n| *n != 0)
                .unwrap_or(2)
                .max(1),
        }
    }

    pub fn active(&self) -> Option<&str> {
        let active = text(&self.state["active_model_id"]);
        (self.enabled && !active.is_empty()).then_some(active)
    }

    pub fn state(&self) -> &Value {
        &self.state
    }

    pub fn success(&mut self, worker_model: &str) {
        if self.active() == Some(worker_model) {
            self.state["provider_error_streak"] = json!(0);
        }
    }

    pub fn transient(&mut self, catalog: &Catalog, worker_model: &str, error: &Value) -> Value {
        self.transient_with_models(worker_model, error, |id| catalog.gemini_card(id).is_some())
    }

    /// The session can supply the actual configured model cards, including
    /// runtime discovery, rather than silently using a different catalog.
    pub fn transient_with_models(
        &mut self,
        worker_model: &str,
        error: &Value,
        available: impl FnOnce(&str) -> bool,
    ) -> Value {
        let failure = error["model_id"]
            .as_str()
            .filter(|s| !s.is_empty())
            .unwrap_or(worker_model)
            .trim();
        let mut result = json!({"enabled":self.enabled,"switched":false,"failure_model_id":failure,
            "active_model_id":worker_model,"streak":0,"threshold":self.threshold,
            "next_model_id":null,"stale_failure":false});
        if !self.enabled || error["kind"] != "PROVIDER_UNAVAILABLE" {
            return result;
        }
        let Some(index) = self.chain.iter().position(|id| id == failure) else {
            return result;
        };
        let active = self.active().unwrap_or(failure);
        result["active_model_id"] = json!(active);
        if failure != active {
            result["stale_failure"] = json!(true);
            return result;
        }
        let streak = self.state["provider_error_streak"].as_i64().unwrap_or(0) + 1;
        self.state["provider_error_streak"] = json!(streak);
        self.state["last_failure"] = json!({"model_id":failure,"http_status":error["http_status"],
            "provider_status":error["provider_status"],"provider_reason":error["provider_reason"],
            "failure_stage":error["failure_stage"],"message":error["message"]});
        result["streak"] = json!(streak);
        let next = self.chain.get(index + 1);
        result["next_model_id"] = json!(next);
        if let Some(next) = next.filter(|id| streak >= self.threshold && available(id)) {
            self.state["active_model_id"] = json!(next);
            self.state["provider_error_streak"] = json!(0);
            self.state["switch_count"] =
                json!(self.state["switch_count"].as_i64().unwrap_or(0) + 1);
            result["active_model_id"] = json!(next);
            result["switched"] = json!(true);
        }
        result
    }
}
