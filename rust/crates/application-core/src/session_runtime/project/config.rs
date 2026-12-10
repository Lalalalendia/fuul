//! Explicit project settings; no worker/runtime dependency.
use crate::types::{Error, Result};
use serde_json::Value;
use std::{path::PathBuf, time::Duration};

pub struct ProjectSettings {
    pub model_id: String,
    pub request: Value,
    pub custom_prompt: String,
    pub output_directory: PathBuf,
    pub suffix: String,
    pub provider: String,
    pub provider_suffixes: Value,
    pub overwrite: bool,
    /// Explicit local-only resume disables all new provider requests.
    pub allow_provider: bool,
    /// Effective session audit flag (explicit; local-only always wins).
    pub semantic_audit_enabled: bool,
    /// Retry registered unaudited/unavailable revisions at this session's tail.
    pub continue_audits: bool,
    /// Generate scoped candidates only; verification remains a separate task.
    pub targeted_repair_enabled: bool,
    pub glossary: Vec<(String, Value)>,
    pub versions: Vec<(String, Value)>,
    pub authority: Value,
    pub snapshots: Value,
    pub context_enabled: bool,
    pub advisory_limit: i64,
    pub split_soft_target: Option<usize>,
    pub chunk_on_error: bool,
    pub fresh_retry: bool,
    pub retry_delay: Duration,
    pub max_transient_retries: u32,
}

impl ProjectSettings {
    pub(super) fn validate(&self) -> Result<()> {
        if self.model_id.is_empty()
            || self.provider.is_empty()
            || self.suffix.is_empty()
            || !self.request.is_object()
            || !self.provider_suffixes.is_object()
            || self.provider_suffixes[&self.provider] != self.suffix
            || self
                .split_soft_target
                .is_some_and(|target| !(1..=80).contains(&target))
            || self.retry_delay.is_zero()
            || self.retry_delay > Duration::from_secs(3600)
            || self.max_transient_retries == 0
            || !matches!(
                self.authority["status"].as_str(),
                Some("READY" | "READY_WITH_WARNINGS" | "EMPTY_EXPECTED")
            )
        {
            return Err(Error::InvalidConfiguration);
        }
        Ok(())
    }
}
