//! RPD preflight and atomic consumption using the original SQLite ledger.
use crate::{
    policy,
    types::{Error, Result},
};
use fuul_provider_core::quota_window;
use fuul_storage_core::rpd_ledger::{RpdLedger, Scope};
use serde_json::{json, Value};
use std::{
    sync::Arc,
    time::{SystemTime, UNIX_EPOCH},
};

#[derive(Clone)]
pub(crate) struct Quota {
    ledger: Arc<RpdLedger>,
    key: String,
    budget: Budget,
    required: i64,
}

#[derive(Clone)]
pub(crate) struct Budget {
    model: String,
    reset: Value,
    shared: Option<Vec<String>>,
    pub(crate) limit: i64,
}

impl Budget {
    pub(crate) fn new(provider: &Value, model: &Value) -> Self {
        let providers = json!({"gemini":provider});
        let id = model["id"].as_str().unwrap_or("");
        let spec = quota_window::budget_spec(&providers, &json!({"provider":"gemini"}), id);
        let shared = spec["shared"].as_bool().unwrap_or(false).then(|| {
            spec["model_ids"]
                .as_array()
                .into_iter()
                .flatten()
                .filter_map(|v| v.as_str().map(str::to_owned))
                .collect()
        });
        Self {
            model: id.to_owned(),
            reset: spec["policy"].clone(),
            shared,
            limit: policy::integer(&model["rpd"]).max(0),
        }
    }

    pub(crate) fn scope<'a>(&'a self, key: &'a str, now: f64) -> Scope<'a> {
        Scope {
            key,
            provider: "gemini",
            model: &self.model,
            since: quota_window::window_start(&self.reset, now, true),
            shared_models: self.shared.as_deref(),
        }
    }
}

impl Quota {
    pub(crate) fn new(
        ledger: Arc<RpdLedger>,
        provider: &Value,
        key: &str,
        model: &Value,
        role: &str,
    ) -> Self {
        Self {
            ledger,
            key: key.to_owned(),
            budget: Budget::new(provider, model),
            required: match role {
                "semantic_audit" => 3,
                "targeted_repair" => 2,
                _ => 1,
            },
        }
    }

    pub(crate) async fn preflight(&self) -> Result<()> {
        if self.budget.limit == 0 {
            return Ok(());
        }
        let quota = self.clone();
        tokio::task::spawn_blocking(move || quota.check())
            .await
            .map_err(|_| Error::Storage)?
    }

    pub(crate) fn check(&self) -> Result<()> {
        if self.budget.limit == 0 {
            return Ok(());
        }
        let used = self
            .ledger
            .count_requests(&self.budget.scope(&self.key, wall_time()?))
            .map_err(|_| Error::Storage)?;
        let remaining = (self.budget.limit - used).max(0);
        if remaining < self.required {
            return Err(Error::Budget {
                remaining,
                required: self.required,
            });
        }
        Ok(())
    }

    pub(crate) fn consume(&self) -> Result<(Option<i64>, Option<i64>)> {
        let now = wall_time()?;
        let (allowed, before, after, _) = self
            .ledger
            .try_consume(
                &self.budget.scope(&self.key, now),
                self.budget.limit,
                self.required,
                now,
            )
            .map_err(|_| Error::Storage)?;
        if !allowed {
            return Err(Error::Budget {
                remaining: before.unwrap_or(0),
                required: self.required,
            });
        }
        Ok((before, after))
    }
}

fn wall_time() -> Result<f64> {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|duration| duration.as_secs_f64())
        .map_err(|_| Error::Storage)
}
