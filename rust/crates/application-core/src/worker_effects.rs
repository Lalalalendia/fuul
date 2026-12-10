//! Apply session-local effects when the worker actually receives a failure.
//! Durable queue updates, authentication status and session cancellation are
//! commands for the owning application; never retry the provider here.
use crate::{session::KeyLease, types::Result, worker_policy};
use serde_json::{json, Value};

impl KeyLease<'_> {
    /// Call once for the task failure that reaches the worker, not for each
    /// internal processor attempt. Use the actual model from Execution.
    pub fn handle_worker_failure(&self, actual_model: &str, input: &Value) -> Result<Value> {
        self.session.model(actual_model)?;
        let decision = worker_policy::decide(input);
        self.apply_worker_effects(actual_model, input, decision)
    }

    pub(crate) fn apply_worker_effects(
        &self,
        actual_model: &str,
        input: &Value,
        mut decision: Value,
    ) -> Result<Value> {
        self.session.model(actual_model)?;
        if decision["failover"] == true {
            let mut error = input["error"].clone();
            error["model_id"] = json!(actual_model);
            // Do not retain arbitrary exception messages in session state.
            error["message"] = Value::Null;
            decision["model_failover"] =
                self.session
                    .models
                    .transient(&self.session.provider, actual_model, &error)?;
        }
        let (key_action, session_action) = actions(&decision);
        if matches!(key_action, "REJECT_AUTH" | "EXHAUST_QUOTA") {
            self.exhaust()?;
        }
        decision["key_status_saved"] =
            json!(self.save_worker_status(actual_model, key_action, &input["error"],));
        decision["key_action"] = json!(key_action);
        decision["session_action"] = json!(session_action);
        Ok(decision)
    }
}

fn actions(decision: &Value) -> (&'static str, &'static str) {
    if decision["exhausted"] == true {
        return ("EXHAUST_QUOTA", "DRAIN_WORKER");
    }
    if decision["action"] != "ABORT_WORKER" {
        return ("KEEP", "CONTINUE");
    }
    match decision["kind"].as_str().unwrap_or("") {
        "AUTHENTICATION" => ("REJECT_AUTH", "DRAIN_WORKER"),
        "QUOTA_EXCEEDED" => ("EXHAUST_QUOTA", "DRAIN_WORKER"),
        "GEOBLOCK" | "MODEL_NOT_FOUND" | "PROVIDER_REQUEST" => ("KEEP", "CANCEL_SESSION"),
        _ => ("KEEP", "DRAIN_WORKER"),
    }
}
